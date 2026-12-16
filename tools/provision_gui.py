#!/usr/bin/env python3
"""sosho ESB セットID注入ツール GUI版

provision_set_id.py と同じフォルダに置いて実行する:
    pip install pyserial
    python provision_gui.py

画面:
  - Xiao接続ランプ (UF2ブートローダー / CDCポート検出)
  - ファームウェアフォルダ選択と、親機/左/右の視覚的な対象選択
  - settings_reset モード切替 (親機/左/右)
  - セットID生成・再生成・表示・コピー、指紋と導出アドレス表示
  - 書き込み/注入/検証の進行表示とログ

セットIDは事実上のペアリング資格情報。記録ファイル sets.jsonl と
画面表示・ログの取り扱いに注意すること。
"""

import json
import queue
import secrets
import shutil
import sys
import threading
import time
import tkinter as tk
from datetime import datetime, timezone
from pathlib import Path
from tkinter import filedialog, messagebox, scrolledtext, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
try:
    import provision_set_id as core
except ImportError:
    root = tk.Tk()
    root.withdraw()
    messagebox.showerror(
        "provision_set_id.py が見つかりません",
        "provision_gui.py と同じフォルダに provision_set_id.py を置いてください。")
    raise SystemExit(1)

# 対象定義: key -> (表示名, UF2アーティファクト名, モード)
# 左右は統合UF2。ボール/パッドはモード注入で切り替える
NORMAL_TARGETS = {
    "dongle": ("親機", "sosho_dongle", None),
    "L_ball": ("左ボール", "sosho_L", "ball"),
    "R_ball": ("右ボール", "sosho_R", "ball"),
    "L_pad": ("左パッド", "sosho_L", "pad"),
    "R_pad": ("右パッド", "sosho_R", "pad"),
}
RESET_TARGETS = {
    "dongle": ("親機", "settings_reset"),
    "L": ("左", "settings_reset"),
    "R": ("右", "settings_reset"),
}
# 左/右はボールとパッドが排他
EXCLUSIVE = {"L_ball": "L_pad", "L_pad": "L_ball",
             "R_ball": "R_pad", "R_pad": "R_ball"}

COLORS = {
    "lamp_off": "#9e9e9e",
    "lamp_boot": "#f9a825",
    "lamp_cdc": "#1e88e5",
    "lamp_busy": "#fb8c00",
    "lamp_ok": "#43a047",
    "lamp_err": "#e53935",
    # 対象ボタン: UF2未検出=グレー、検出済み=薄い緑、選択中=濃い緑
    "btn_missing_bg": "#e0e0e0",
    "btn_missing_fg": "#757575",
    "btn_found_bg": "#c8e6c9",
    "btn_found_fg": "#1b3a1e",
    "btn_selected_bg": "#558b2f",
    "btn_selected_fg": "#ffffff",
    # settings_reset モード: どぎつくない赤系
    "btn_reset_bg": "#f2c9c7",
    "btn_reset_fg": "#5d2320",
    "btn_reset_selected_bg": "#b5524d",
    "btn_reset_selected_fg": "#ffffff",
}


def scan_firmware(folder: Path):
    """フォルダ以下から対象ごとのUF2を探す。{artifact_name: Path}"""
    found = {}
    if folder and folder.is_dir():
        for uf2 in sorted(folder.rglob("*.uf2")):
            for name in ("sosho_dongle", "sosho_L", "sosho_R",
                         "settings_reset"):
                # 旧UF2 (sosho_L_trackball等) は拾わない
                if (uf2.name == f"{name}.uf2"
                        or uf2.name.startswith(f"{name}-")) \
                        and name not in found:
                    found[name] = uf2
    return found


class Cancelled(Exception):
    pass


class App:
    def __init__(self, root):
        self.root = root
        root.title("sosho セットID注入ツール")
        root.geometry("780x760")
        root.minsize(680, 640)

        self.ui_queue = queue.Queue()
        self.cancel_event = threading.Event()
        self.next_event = threading.Event()
        self.worker = None
        self.busy = False
        self.firmware_dir = None
        self.found_uf2 = {}
        # 選択なしスタート。選んだ順がそのまま書き込み順になる
        self.selected_order = []
        self.selected_reset_order = []
        self.target_buttons = {}
        self.reset_buttons = {}
        self.target_badges = {}
        self.reset_badges = {}
        self.flow_labels = []
        self.flow_index = -1  # 実行中のフロー位置 (-1=未実行)
        self.state_labels = {}

        self._build_ui()
        self._refresh_target_buttons()
        self._refresh_reset_buttons()
        self._refresh_flow()
        self._update_id_info()
        self.log("準備完了。ファームウェアフォルダを選んでください。")
        self.log("セットIDは未生成です。「新規生成」で作るか、既存IDを貼り付けてください。")

        threading.Thread(target=self._lamp_poller, daemon=True).start()
        self.root.after(100, self._drain_queue)

    # ------------------------------------------------------------------
    # UI構築
    # ------------------------------------------------------------------

    def _build_ui(self):
        pad = {"padx": 8, "pady": 4}

        # 接続ランプ + 状態
        top = ttk.Frame(self.root)
        top.pack(fill="x", **pad)
        self.lamp = tk.Canvas(top, width=26, height=26, highlightthickness=0)
        self.lamp.pack(side="left")
        self.lamp_circle = self.lamp.create_oval(
            3, 3, 23, 23, fill=COLORS["lamp_off"], outline="#616161")
        self.lamp_text = ttk.Label(top, text="Xiao未接続", font=("", 11, "bold"))
        self.lamp_text.pack(side="left", padx=6)
        self.status_text = ttk.Label(top, text="")
        self.status_text.pack(side="left", padx=6)

        # フォルダ選択
        folder_frame = ttk.LabelFrame(self.root, text="ファームウェア")
        folder_frame.pack(fill="x", **pad)
        row = ttk.Frame(folder_frame)
        row.pack(fill="x", padx=6, pady=6)
        ttk.Label(row, text="ファームウェアフォルダ:").pack(side="left")
        self.folder_var = tk.StringVar(value="(未選択)")
        ttk.Entry(row, textvariable=self.folder_var, state="readonly").pack(
            side="left", fill="x", expand=True, padx=6)
        ttk.Button(row, text="開く", command=self._choose_folder).pack(side="left")

        # モード切替
        mode_row = ttk.Frame(folder_frame)
        mode_row.pack(fill="x", padx=6, pady=(0, 6))
        self.reset_mode = tk.BooleanVar(value=False)
        ttk.Checkbutton(
            mode_row, text="settings_reset モード（Settings消去用・セットIDも消えます）",
            variable=self.reset_mode, command=self._on_mode_change).pack(side="left")
        self.skip_flash = tk.BooleanVar(value=False)
        self.skip_flash_cb = ttk.Checkbutton(
            mode_row, text="書き込み省略（ID注入のみ）", variable=self.skip_flash)
        self.skip_flash_cb.pack(side="right")

        ttk.Label(folder_frame,
                  text="書き込みたい場所を選んでください（複数選択できます。選んだ順に書き込みます）"
                  ).pack(anchor="w", padx=6, pady=(2, 0))

        # 対象選択 (通常)
        self.normal_frame = ttk.Frame(folder_frame)
        self.normal_frame.pack(fill="x", padx=6, pady=(0, 8))
        self._target_button(self.normal_frame, "dongle", 0, 0, colspan=2)
        self._target_button(self.normal_frame, "L_ball", 1, 0)
        self._target_button(self.normal_frame, "R_ball", 1, 1)
        self._target_button(self.normal_frame, "L_pad", 2, 0)
        self._target_button(self.normal_frame, "R_pad", 2, 1)
        self.normal_frame.columnconfigure(0, weight=1)
        self.normal_frame.columnconfigure(1, weight=1)

        # 対象選択 (settings_reset)
        self.reset_frame = ttk.Frame(folder_frame)
        self._reset_button(self.reset_frame, "dongle", 0, 0, colspan=2)
        self._reset_button(self.reset_frame, "L", 1, 0)
        self._reset_button(self.reset_frame, "R", 1, 1)
        self.reset_frame.columnconfigure(0, weight=1)
        self.reset_frame.columnconfigure(1, weight=1)

        # セットID
        id_frame = ttk.LabelFrame(self.root, text="セットID")
        id_frame.pack(fill="x", **pad)
        row = ttk.Frame(id_frame)
        row.pack(fill="x", padx=6, pady=6)
        self.id_label = ttk.Label(row, text="現在のID:")
        self.id_label.pack(side="left", padx=(0, 6))
        self.id_var = tk.StringVar()
        self.id_var.trace_add("write", lambda *_: self._update_id_info())
        # 現在のセットIDは常に見えるよう平文・大きめ表示 (マスクしない)
        self.id_entry = ttk.Entry(row, textvariable=self.id_var,
                                  font=("Consolas", 12, "bold"))
        self.id_entry.pack(side="left", fill="x", expand=True)
        self.id_buttons = []
        for text, cmd in (("新規生成", self._generate_id),
                          ("再生成", self._generate_id),
                          ("コピー", self._copy_id)):
            btn = ttk.Button(row, text=text, command=cmd)
            btn.pack(side="left", padx=(6, 0))
            self.id_buttons.append(btn)
        self.id_info = ttk.Label(id_frame, text="", font=("Consolas", 9))
        self.id_info.pack(anchor="w", padx=6, pady=(0, 6))

        # 実行ボタン + 進行表示
        run_frame = ttk.Frame(self.root)
        run_frame.pack(fill="x", **pad)
        self.start_btn = ttk.Button(run_frame, text="開始", command=self._start)
        self.start_btn.pack(side="left")
        self.next_btn = ttk.Button(run_frame, text="次へ（接続済み）",
                                   command=self.next_event.set, state="disabled")
        self.next_btn.pack(side="left", padx=6)
        self.cancel_btn = ttk.Button(run_frame, text="中止",
                                     command=self._cancel, state="disabled")
        self.cancel_btn.pack(side="left")
        self.progress = ttk.Progressbar(run_frame, mode="indeterminate", length=220)
        self.progress.pack(side="right")
        self.progress_text = ttk.Label(self.root, text="")
        self.progress_text.pack(anchor="w", padx=8)
        self.flow_frame = ttk.Frame(self.root)
        self.flow_frame.pack(fill="x", padx=8, pady=(0, 4))

        # ログ
        log_frame = ttk.LabelFrame(self.root, text="ログ")
        log_frame.pack(fill="both", expand=True, **pad)
        self.log_box = scrolledtext.ScrolledText(
            log_frame, height=14, state="disabled", font=("Consolas", 9))
        self.log_box.pack(fill="both", expand=True, padx=6, pady=6)

    def _target_button(self, parent, key, row, col, colspan=1):
        label = NORMAL_TARGETS[key][0]
        btn = tk.Button(parent, text=label, height=2,
                        command=lambda k=key: self._toggle_target(k))
        btn.grid(row=row, column=col, columnspan=colspan,
                 sticky="ew", padx=4, pady=4)
        self.target_buttons[key] = btn
        self.target_badges[key] = tk.Label(
            parent, text="", relief="solid", borderwidth=1,
            bg="#ffffff", fg="#333333", font=("", 9, "bold"), padx=4)

    def _reset_button(self, parent, key, row, col, colspan=1):
        label, _ = RESET_TARGETS[key]
        btn = tk.Button(parent, text=label, height=2,
                        command=lambda k=key: self._toggle_reset(k))
        btn.grid(row=row, column=col, columnspan=colspan,
                 sticky="ew", padx=4, pady=4)
        self.reset_buttons[key] = btn
        self.reset_badges[key] = tk.Label(
            parent, text="", relief="solid", borderwidth=1,
            bg="#ffffff", fg="#333333", font=("", 9, "bold"), padx=4)

    # ------------------------------------------------------------------
    # UI状態
    # ------------------------------------------------------------------

    def _choose_folder(self):
        chosen = filedialog.askdirectory(title="ファームウェアフォルダを選択")
        if not chosen:
            return
        self.firmware_dir = Path(chosen)
        self.folder_var.set(chosen)
        self.found_uf2 = scan_firmware(self.firmware_dir)
        self._refresh_target_buttons()
        self._refresh_reset_buttons()
        if self.found_uf2:
            self.log("UF2を検出: " + ", ".join(
                f"{name} ({p.name})" for name, p in sorted(self.found_uf2.items())))
        else:
            self.log("このフォルダ以下にUF2が見つかりません。")

    def _on_mode_change(self):
        reset = self.reset_mode.get()
        # resetモードではセットIDを使わないので欄ごとグレーアウト
        state = "disabled" if reset else "normal"
        self.id_entry.configure(state=state)
        for btn in self.id_buttons:
            btn.configure(state=state)
        self.id_label.configure(foreground="#9e9e9e" if reset else "")
        self.id_info.configure(foreground="#9e9e9e" if reset else "")
        if reset:
            self.normal_frame.pack_forget()
            self.reset_frame.pack(fill="x", padx=6, pady=(0, 8))
            self.skip_flash_cb.configure(state="disabled")
            self.log("settings_reset モード: 書き込むとSettings（セットID含む）が消えます。"
                     "その後、通常ファームウェアの書き込みとID再注入が必要です。")
        else:
            self.reset_frame.pack_forget()
            self.normal_frame.pack(fill="x", padx=6, pady=(0, 8))
            self.skip_flash_cb.configure(state="normal")
        self._refresh_flow()

    def _toggle_target(self, key):
        if key in self.selected_order:
            self.selected_order.remove(key)
        else:
            other = EXCLUSIVE.get(key)
            if other in self.selected_order:
                # ボール⇔パッド切替は順番の位置を引き継ぐ
                self.selected_order[self.selected_order.index(other)] = key
            else:
                self.selected_order.append(key)
        self.flow_index = -1
        self._refresh_target_buttons()
        self._refresh_flow()

    def _toggle_reset(self, key):
        if key in self.selected_reset_order:
            self.selected_reset_order.remove(key)
        else:
            self.selected_reset_order.append(key)
        self.flow_index = -1
        self._refresh_reset_buttons()
        self._refresh_flow()

    def _current_order(self):
        if self.reset_mode.get():
            return [(RESET_TARGETS[k][0], RESET_TARGETS[k][1], None)
                    for k in self.selected_reset_order]
        return [NORMAL_TARGETS[k] for k in self.selected_order]

    def _refresh_flow(self):
        for widget in self.flow_frame.winfo_children():
            widget.destroy()
        self.flow_labels = []
        targets = self._current_order()
        if not targets:
            ttk.Label(self.flow_frame, text="（未選択）",
                      foreground="#757575").pack(side="left")
        for i, (label, _artifact, _mode) in enumerate(targets):
            if i:
                ttk.Label(self.flow_frame, text=" → ").pack(side="left")
            chip = tk.Label(self.flow_frame, text=f"{i + 1}:{label}",
                            relief="solid", borderwidth=1, padx=8, pady=2)
            chip.pack(side="left")
            self.flow_labels.append(chip)
        self._style_flow()
        if hasattr(self, "start_btn") and not self.busy:
            self.start_btn.configure(
                state="normal" if targets else "disabled")

    def _style_flow(self):
        for i, chip in enumerate(self.flow_labels):
            label = chip.cget("text").split(":", 1)[1].replace(" ✓", "")
            if self.flow_index < 0:
                chip.configure(text=f"{i + 1}:{label}",
                               bg="#f5f5f5", fg="#333333")
            elif i < self.flow_index:
                chip.configure(text=f"{i + 1}:{label} ✓",
                               bg="#c8e6c9", fg="#1b3a1e")
            elif i == self.flow_index:
                chip.configure(text=f"{i + 1}:{label}",
                               bg="#ffe0b2", fg="#4e342e")
            else:
                chip.configure(text=f"{i + 1}:{label}",
                               bg="#f5f5f5", fg="#333333")

    def _style_button(self, btn, label, artifact, selected, reset=False):
        uf2 = self.found_uf2.get(artifact)
        state = self.state_labels.get(label, "")
        text = ("✓ " if selected else "") + label
        if uf2:
            text += f"\n{uf2.name}"
        elif self.firmware_dir:
            text += "\n(UF2なし)"
        if state:
            text += f"\n[{state}]"
        if reset:
            if selected and uf2:
                bg, fg = COLORS["btn_reset_selected_bg"], COLORS["btn_reset_selected_fg"]
            elif uf2:
                bg, fg = COLORS["btn_reset_bg"], COLORS["btn_reset_fg"]
            elif selected:
                bg, fg = "#c48a87", "#ffffff"
            else:
                bg, fg = "#e6d2d1", COLORS["btn_missing_fg"]
        elif selected and uf2:
            bg, fg = COLORS["btn_selected_bg"], COLORS["btn_selected_fg"]
        elif uf2:
            bg, fg = COLORS["btn_found_bg"], COLORS["btn_found_fg"]
        elif selected:
            # ファームウェア未読込時はグレー系のまま (✓と凹みで選択表示)
            bg, fg = "#9e9e9e", "#ffffff"
        else:
            bg, fg = COLORS["btn_missing_bg"], COLORS["btn_missing_fg"]
        btn.configure(text=text, bg=bg, fg=fg,
                      relief="sunken" if selected else "raised")

    def _refresh_badges(self, badges, buttons, order):
        for key, badge in badges.items():
            if key in order:
                badge.configure(text=f"{order.index(key) + 1}番目")
                badge.place(in_=buttons[key], relx=1.0, rely=0.0,
                            anchor="ne", x=-4, y=4)
                badge.lift()
            else:
                badge.place_forget()

    def _refresh_target_buttons(self):
        for key, btn in self.target_buttons.items():
            label, artifact, _mode = NORMAL_TARGETS[key]
            self._style_button(btn, label, artifact,
                               key in self.selected_order)
        self._refresh_badges(self.target_badges, self.target_buttons,
                             self.selected_order)

    def _refresh_reset_buttons(self):
        for key, btn in self.reset_buttons.items():
            label, artifact = RESET_TARGETS[key]
            self._style_button(btn, label, artifact,
                               key in self.selected_reset_order, reset=True)
        self._refresh_badges(self.reset_badges, self.reset_buttons,
                             self.selected_reset_order)

    def _generate_id(self):
        old = self.id_var.get().strip()
        new = secrets.token_bytes(16).hex()
        self.id_var.set(new)
        derived = core.derive(bytes.fromhex(new))
        if old and old != new:
            self.log(f"セットIDを再生成: {old} -> {new}（指紋 {derived['fingerprint']}）")
        else:
            self.log(f"セットIDを生成: {new}（指紋 {derived['fingerprint']}）")

    def _copy_id(self):
        value = self.id_var.get().strip()
        if not value:
            self.log("コピーするセットIDがありません。")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(value)
        self.log(f"セットIDをクリップボードへコピー: {value}")

    def _current_set_id(self):
        text = self.id_var.get().strip().lower()
        if not text:
            return None
        try:
            raw = bytes.fromhex(text)
        except ValueError:
            return None
        return raw if len(raw) == 16 else None

    def _update_id_info(self):
        raw = self._current_set_id()
        if raw is None:
            text = self.id_var.get().strip()
            self.id_info.configure(
                text="未生成（開始時に自動生成します）" if not text
                else "32桁のhexではありません")
            return
        d = core.derive(raw)
        self.id_info.configure(
            text=(f"指紋 {d['fingerprint']}   base0 {d['base0']}   "
                  f"base1 {d['base1']}   prefix {d['prefix']}"))

    def log(self, message):
        stamp = datetime.now().strftime("%H:%M:%S")
        self.log_box.configure(state="normal")
        self.log_box.insert("end", f"[{stamp}] {message}\n")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    # ------------------------------------------------------------------
    # ランプ監視
    # ------------------------------------------------------------------

    def _lamp_poller(self):
        while True:
            drive = None
            ports = []
            try:
                for mount in core.candidate_mounts():
                    try:
                        if (mount / "INFO_UF2.TXT").exists():
                            drive = mount
                            break
                    except OSError:
                        continue
            except Exception:
                pass
            try:
                ports = sorted(core.list_serial_ports().keys())
            except BaseException:
                ports = []
            self.ui_queue.put(("lamp", drive, ports))
            time.sleep(1.0)

    def _set_lamp(self, color, text):
        self.lamp.itemconfigure(self.lamp_circle, fill=color)
        self.lamp_text.configure(text=text)

    # ------------------------------------------------------------------
    # 実行
    # ------------------------------------------------------------------

    def _start(self):
        if self.busy:
            return
        reset = self.reset_mode.get()
        targets = self._current_order()  # 選んだ順＝書き込み順

        if not targets:
            messagebox.showwarning("対象なし", "対象を1つ以上選んでください。")
            return
        skip_flash = self.skip_flash.get() and not reset
        if not skip_flash:
            if not self.firmware_dir:
                messagebox.showwarning(
                    "フォルダ未選択", "ファームウェアフォルダを選んでください。")
                return
            missing = [label for label, artifact, _mode in targets
                       if artifact not in self.found_uf2]
            if missing:
                messagebox.showwarning(
                    "UF2がありません",
                    "次の対象のUF2が見つかりません: " + ", ".join(missing))
                return

        set_id = None
        if not reset:
            set_id = self._current_set_id()
            if set_id is None:
                if self.id_var.get().strip():
                    messagebox.showwarning(
                        "セットID不正", "セットIDは32桁のhexで入力してください。")
                    return
                self._generate_id()
                set_id = self._current_set_id()

        summary = "、".join(label for label, _, _ in targets)
        if reset:
            detail = (f"settings_reset を {summary} に書き込みます。\n"
                      "Settings（セットID含む）が消えます。よろしいですか？")
        else:
            derived = core.derive(set_id)
            detail = (f"対象: {summary}\n"
                      f"セットID: {set_id.hex()}\n"
                      f"指紋: {derived['fingerprint']}\n"
                      f"{'書き込み省略、ID+モード注入のみ' if skip_flash else 'UF2書き込み + ID+モード注入'}\n"
                      "開始しますか？")
        if not messagebox.askyesno("開始確認", detail):
            return

        self.busy = True
        self.cancel_event.clear()
        self.next_event.clear()
        self.state_labels = {}
        self._refresh_target_buttons()
        self._refresh_reset_buttons()
        self.start_btn.configure(state="disabled")
        self.cancel_btn.configure(state="normal")
        self.next_btn.configure(state="normal")
        self.progress.start(12)
        self.worker = threading.Thread(
            target=self._run, args=(targets, reset, skip_flash, set_id),
            daemon=True)
        self.worker.start()

    def _cancel(self):
        self.cancel_event.set()
        self.next_event.set()
        self.log("中止を要求しました（現在の待ち処理の区切りで止まります）。")

    def _check_cancel(self):
        if self.cancel_event.is_set():
            raise Cancelled()

    def _ui(self, *item):
        self.ui_queue.put(item)

    def _run(self, targets, reset, skip_flash, set_id):
        done = []
        try:
            expected = core.derive(set_id) if set_id else None
            if set_id:
                self._ui("log", f"セットID: {set_id.hex()}  指紋: {expected['fingerprint']}")
            for index, (label, artifact, mode) in enumerate(targets, 1):
                self._check_cancel()
                self._ui("progress", f"{index}/{len(targets)}台目: {label}")
                self._ui("flow_index", index - 1)
                self._ui("state", label, "接続待ち")
                self._ui("log", f"=== {label} ===")
                if skip_flash:
                    self._ui("log", f"{label} をUSB接続して「次へ」を押してください。")
                    self._wait_next()
                    before_ports = set()
                else:
                    uf2 = self.found_uf2[artifact]
                    self._ui("log", f"{label} をUF2ブートローダーモードで接続してください"
                                    "（リセット2回押し等）。検出したら自動で書き込みます。")
                    self._wait_bootloader_or_next()
                    self._ui("state", label, "書き込み中")
                    self._ui("busy_lamp", f"{label} 書き込み中")
                    self._flash(uf2, label)
                    before_ports = set()
                if not reset:
                    self._ui("state", label, "注入・検証中")
                    self._ui("busy_lamp", f"{label} ID注入中")
                    self._inject_and_verify(label, set_id.hex(), expected,
                                            before_ports, mode)
                self._ui("state", label, "完了")
                done.append(label)
                self._ui("log", f"{label}: 完了")
            self._ui("flow_index", len(targets))
            if not reset:
                self._record(set_id, expected, done)
            self._ui("done", True,
                     "全対象が完了しました。" if not reset else
                     "settings_reset 完了。通常ファームウェアを書き直し、"
                     "セットIDを再注入してください。")
        except Cancelled:
            self._ui("done", False, "中止しました。")
        except BaseException as exc:  # SystemExit含む
            self._ui("done", False, f"エラー: {exc}")

    def _wait_next(self):
        self.next_event.clear()
        while not self.next_event.wait(0.2):
            self._check_cancel()
        self.next_event.clear()

    def _find_drive(self):
        for mount in core.candidate_mounts():
            try:
                if (mount / "INFO_UF2.TXT").exists():
                    return mount
            except OSError:
                continue
        return None

    def _wait_bootloader_or_next(self, timeout=300):
        self.next_event.clear()
        deadline = time.time() + timeout
        while time.time() < deadline:
            self._check_cancel()
            if self._find_drive() is not None or self.next_event.is_set():
                self.next_event.clear()
                return
            time.sleep(0.5)
        raise RuntimeError("ブートローダードライブが見つかりませんでした")

    def _flash(self, uf2, label):
        drive = self._find_drive()
        deadline = time.time() + 120
        while drive is None and time.time() < deadline:
            self._check_cancel()
            time.sleep(0.5)
            drive = self._find_drive()
        if drive is None:
            raise RuntimeError("ブートローダードライブが見つかりませんでした")
        self._ui("log", f"検出: {drive} へ {uf2.name} をコピーします")
        shutil.copyfile(uf2, drive / uf2.name)
        self._ui("log", "コピー完了。再起動を待っています...")
        for _ in range(30):
            self._check_cancel()
            try:
                if not (drive / "INFO_UF2.TXT").exists():
                    break
            except OSError:
                break
            time.sleep(1)
        time.sleep(3)

    def _wait_ports(self, before, timeout):
        deadline = time.time() + timeout
        while time.time() < deadline:
            self._check_cancel()
            now = core.list_serial_ports()
            new = [d for d in now if d not in before]
            if new:
                return new
            time.sleep(0.5)
        return []

    def _pick_shell(self, candidates):
        for port in candidates:
            self._check_cancel()
            try:
                resp = core.shell_command(port, "esb show", wait=2.0)
            except Exception:
                continue
            if "provisioned:" in resp:
                return port, resp
        return None, ""

    def _inject_and_verify(self, label, set_id_hex, expected, before_ports, mode=None):
        self._ui("log", "CDCシェルポートを待っています...")
        candidates = self._wait_ports(before_ports, timeout=60)
        if not candidates:
            candidates = list(core.list_serial_ports().keys())
        port, resp = self._pick_shell(candidates)
        if port is None:
            raise RuntimeError(
                "esb show に応答するCDCポートが見つかりませんでした。"
                "シェル有効ファームウェアか、USB接続を確認してください")
        self._ui("log", f"シェル接続: {port}\n現在の状態:\n{core.indent(resp.strip())}")

        resp = core.shell_command(port, f"esb set-id {set_id_hex}")
        self._ui("log", f"注入結果:\n{core.indent(resp.strip())}")
        if expected["fingerprint"] not in resp:
            raise RuntimeError("指紋が一致しません。注入に失敗した可能性があります")

        if mode:
            resp = core.shell_command(port, f"zeroshift set {mode}")
            self._ui("log", f"モード注入結果:\n{core.indent(resp.strip())}")
            if f"saved: {mode}" not in resp:
                raise RuntimeError("モード保存に失敗した可能性があります。"
                                   "ZeroShift入りファームウェアか確認してください")

        self._ui("log", "再起動します...")
        before = set(core.list_serial_ports().keys())
        try:
            core.shell_command(port, "kernel reboot cold", wait=1.0)
        except Exception:
            pass
        time.sleep(2)
        candidates = self._wait_ports(before - {port}, timeout=30)
        if not candidates:
            self._ui("log", "自動再起動できなかったようです。デバイスをリセットして"
                            "「次へ」を押してください。")
            self._wait_next()
            candidates = list(core.list_serial_ports().keys())
        port, resp = self._pick_shell(candidates)
        if port is None:
            raise RuntimeError("再起動後にシェルへ再接続できませんでした")
        self._ui("log", f"再起動後の状態:\n{core.indent(resp.strip())}")
        ok = (f"fingerprint: {expected['fingerprint']}" in resp
              and f"applied base0: {expected['base0']}" in resp
              and f"applied base1: {expected['base1']}" in resp)
        if not ok:
            raise RuntimeError("再起動後のアドレスが期待値と一致しません")
        self._ui("log", "OK: セットIDが適用されています")
        if mode:
            resp = core.shell_command(port, "zeroshift show")
            self._ui("log", f"モード状態:\n{core.indent(resp.strip())}")
            if f"active: {mode}" not in resp:
                raise RuntimeError("再起動後にモードが有効になっていません。"
                                   "モジュール接続とCSスイッチ位置を確認してください")
            self._ui("log", f"OK: モード {mode} が有効です")

    def _record(self, set_id, expected, done):
        record = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "set_id": set_id.hex(),
            "targets_done": done,
            **expected,
        }
        path = Path(__file__).resolve().parent / "sets.jsonl"
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
        self._ui("log", f"記録を {path} に追記しました。")
        self._ui("log", f"セットID: {set_id.hex()}（指紋 {expected['fingerprint']}）")

    # ------------------------------------------------------------------
    # ワーカーからのUI更新
    # ------------------------------------------------------------------

    def _drain_queue(self):
        try:
            while True:
                item = self.ui_queue.get_nowait()
                kind = item[0]
                if kind == "lamp":
                    _, drive, ports = item
                    if not self.busy:
                        if drive is not None:
                            self._set_lamp(COLORS["lamp_boot"],
                                           f"ブートローダー検出: {drive}")
                        elif ports:
                            self._set_lamp(COLORS["lamp_cdc"],
                                           "CDCポート: " + ", ".join(ports))
                        else:
                            self._set_lamp(COLORS["lamp_off"], "Xiao未接続")
                elif kind == "log":
                    for line in str(item[1]).splitlines():
                        self.log(line)
                elif kind == "progress":
                    self.progress_text.configure(text=item[1])
                elif kind == "flow_index":
                    self.flow_index = item[1]
                    self._style_flow()
                elif kind == "state":
                    self.state_labels[item[1]] = item[2]
                    self._refresh_target_buttons()
                    self._refresh_reset_buttons()
                elif kind == "busy_lamp":
                    self._set_lamp(COLORS["lamp_busy"], item[1])
                elif kind == "done":
                    _, ok, message = item
                    self.busy = False
                    self.progress.stop()
                    self.progress_text.configure(text=message)
                    self.start_btn.configure(state="normal")
                    self.cancel_btn.configure(state="disabled")
                    self.next_btn.configure(state="disabled")
                    self._set_lamp(COLORS["lamp_ok"] if ok else COLORS["lamp_err"],
                                   "完了" if ok else "エラー/中止")
                    self.log(message)
                    if ok:
                        messagebox.showinfo("完了", message)
                    else:
                        messagebox.showerror("エラー/中止", message)
        except queue.Empty:
            pass
        self.root.after(100, self._drain_queue)


def main():
    root = tk.Tk()
    App(root)
    root.mainloop()


if __name__ == "__main__":
    main()
