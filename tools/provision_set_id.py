#!/usr/bin/env python3
"""sosho ESB セットID注入ツール

ドングル + L + R の3台に、共通ファームウェア (UF2) を書き込み、
同じセットIDを USB CDC シェル経由で注入して検証する。

使い方 (Windows / macOS / Linux):
    pip install pyserial
    python provision_set_id.py --firmware-dir <firmwareフォルダ>

    # 既存セットIDを再注入する場合
    python provision_set_id.py --firmware-dir <dir> --set-id <32桁hex>

    # ファームウェア書き込みを省略してID注入だけ
    python provision_set_id.py --skip-flash

    # 導出アドレスの確認だけ
    python provision_set_id.py derive <32桁hex>

セットIDは事実上のペアリング資格情報。記録ファイル (既定 sets.jsonl)
にはIDそのものが入るので、取り扱いに注意すること。
"""

import argparse
import hashlib
import json
import os
import secrets
import shutil
import string
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

DOMAIN = b"zmk-esb-set-id-v1"
ROLES = [
    ("dongle", "sosho_dongle"),
    ("L", "sosho_L"),  # 統合UF2。ボール/パッドは --mode で選ぶ
    ("R", "sosho_R"),
]
BOOTLOADER_LABEL_HINTS = ("XIAO", "NICENANO", "NRF52", "BOOT")


# ----------------------------------------------------------------------
# アドレス導出 (ファームウェア set_id.c と同一アルゴリズム)
# ----------------------------------------------------------------------

def _sanitize(byte, used):
    for i in range(256):
        cand = (byte + i * 0x3D) & 0xFF
        if cand in (0x00, 0xFF, 0x55, 0xAA):
            continue
        if cand in used:
            continue
        return cand
    return byte  # unreachable


def derive(set_id: bytes):
    h = hashlib.sha256(DOMAIN + set_id).digest()
    base0, base1, prefix = [], [], []
    for i in range(4):
        base0.append(_sanitize(h[i], base0))
    for i in range(4):
        base1.append(_sanitize(h[4 + i], base1))
    for i in range(8):
        prefix.append(_sanitize(h[8 + i], prefix))
    return {
        "fingerprint": h[16:20].hex(),
        "base0": bytes(base0).hex(),
        "base1": bytes(base1).hex(),
        "prefix": bytes(prefix).hex(),
    }


# ----------------------------------------------------------------------
# UF2 ブートローダードライブ検出と書き込み
# ----------------------------------------------------------------------

def candidate_mounts():
    if sys.platform.startswith("win"):
        for letter in string.ascii_uppercase:
            p = Path(f"{letter}:\\")
            if p.exists():
                yield p
    elif sys.platform == "darwin":
        vols = Path("/Volumes")
        if vols.exists():
            yield from vols.iterdir()
    else:
        for base in (Path("/media") / os.environ.get("USER", ""),
                     Path("/run/media") / os.environ.get("USER", ""),
                     Path("/mnt")):
            if base.exists():
                yield from base.iterdir()


def find_bootloader_drive(timeout=120):
    """INFO_UF2.TXT を持つドライブを探す。"""
    deadline = time.time() + timeout
    while time.time() < deadline:
        for mount in candidate_mounts():
            try:
                if (mount / "INFO_UF2.TXT").exists():
                    return mount
            except OSError:
                continue
        time.sleep(1)
    return None


def flash_uf2(uf2_path: Path):
    print(f"  ブートローダードライブを待っています"
          f"（リセットボタン2回押し等でUF2モードにしてください）...")
    drive = find_bootloader_drive()
    if drive is None:
        raise SystemExit("ブートローダードライブが見つかりませんでした")
    print(f"  検出: {drive} へ {uf2_path.name} をコピーします")
    shutil.copyfile(uf2_path, drive / uf2_path.name)
    # コピー完了後にデバイスが再起動してドライブが消えるのを待つ
    for _ in range(30):
        if not (drive / "INFO_UF2.TXT").exists():
            break
        time.sleep(1)
    print("  書き込み完了、再起動を待っています...")
    time.sleep(3)


def find_uf2(firmware_dir: Path, artifact_name: str):
    # 旧UF2 (sosho_L_trackball等) は拾わない
    matches = sorted(
        p for p in firmware_dir.rglob("*.uf2")
        if p.name == f"{artifact_name}.uf2"
        or p.name.startswith(f"{artifact_name}-"))
    if not matches:
        raise SystemExit(f"{artifact_name}.uf2 が {firmware_dir} にありません")
    return matches[0]


# ----------------------------------------------------------------------
# CDC シェル
# ----------------------------------------------------------------------

def list_serial_ports():
    try:
        from serial.tools import list_ports
    except ImportError:
        raise SystemExit("pyserial が必要です: pip install pyserial")
    return {p.device: p for p in list_ports.comports()}


def wait_new_serial_port(before, timeout=60):
    deadline = time.time() + timeout
    while time.time() < deadline:
        now = list_serial_ports()
        new = [d for d in now if d not in before]
        if new:
            # CDC が複数ある場合は最後に現れたものを優先しつつ全候補を返す
            return new
        time.sleep(1)
    return []


def shell_command(port, command, wait=2.0):
    import serial
    with serial.Serial(port, 115200, timeout=0.5) as ser:
        ser.reset_input_buffer()
        ser.write(b"\r\n")
        time.sleep(0.3)
        ser.read(4096)
        ser.write(command.encode() + b"\r\n")
        out = b""
        deadline = time.time() + wait
        while time.time() < deadline:
            chunk = ser.read(4096)
            if chunk:
                out += chunk
                deadline = time.time() + 0.8
        return out.decode(errors="replace")


def pick_shell_port(candidates):
    """esb show に応答するポートを探す (Studio用CDC等と区別する)。"""
    for port in candidates:
        try:
            resp = shell_command(port, "esb show", wait=2.0)
        except Exception:
            continue
        if "provisioned:" in resp:
            return port, resp
    return None, ""


def inject_and_verify(set_id_hex, expected, before_ports, mode=None):
    print("  CDCシェルポートを待っています...")
    candidates = wait_new_serial_port(before_ports)
    if not candidates:
        # 既存ポートも候補にする (書き込み省略時など)
        candidates = list(list_serial_ports().keys())
    port, resp = pick_shell_port(candidates)
    if port is None:
        raise SystemExit(
            "esb show に応答するCDCポートが見つかりませんでした。"
            "シェルが有効なファームウェアか、USB接続を確認してください")
    print(f"  シェル接続: {port}")
    print("  現在の状態:\n" + indent(resp.strip()))

    resp = shell_command(port, f"esb set-id {set_id_hex}")
    print("  注入結果:\n" + indent(resp.strip()))
    if expected["fingerprint"] not in resp:
        raise SystemExit("指紋が一致しません。注入に失敗した可能性があります")

    if mode:
        resp = shell_command(port, f"zeroshift set {mode}")
        print("  モード注入結果:\n" + indent(resp.strip()))
        if f"saved: {mode}" not in resp:
            raise SystemExit("モード保存に失敗した可能性があります。"
                             "ZeroShift入りファームウェアか確認してください")

    # 再起動して反映を確認する。kernel reboot が使えなければ手動リセット。
    print("  再起動します...")
    before = set(list_serial_ports().keys())
    try:
        shell_command(port, "kernel reboot cold", wait=1.0)
    except Exception:
        pass
    time.sleep(2)
    candidates = wait_new_serial_port(before - {port}, timeout=30)
    if not candidates:
        input("  自動再起動できなかったようです。"
              "デバイスをリセットしてから Enter を押してください...")
        candidates = list(list_serial_ports().keys())
    port, resp = pick_shell_port(candidates)
    if port is None:
        raise SystemExit("再起動後にシェルへ再接続できませんでした")
    print("  再起動後の状態:\n" + indent(resp.strip()))
    ok = (f"fingerprint: {expected['fingerprint']}" in resp
          and f"applied base0: {expected['base0']}" in resp
          and f"applied base1: {expected['base1']}" in resp)
    if not ok:
        raise SystemExit("再起動後のアドレスが期待値と一致しません")
    print("  OK: セットIDが適用されています")
    if mode:
        resp = shell_command(port, "zeroshift show")
        print("  モード状態:\n" + indent(resp.strip()))
        if f"active: {mode}" not in resp:
            raise SystemExit("再起動後にモードが有効になっていません。"
                             "モジュール接続とCSスイッチ位置を確認してください")
        print(f"  OK: モード {mode} が有効です")


def indent(text):
    return "\n".join("    " + line for line in text.splitlines())


# ----------------------------------------------------------------------
# メイン
# ----------------------------------------------------------------------

def main():
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("command", nargs="?", default="provision",
                        choices=["provision", "derive"])
    parser.add_argument("derive_id", nargs="?", help="derive 用セットID (32桁hex)")
    parser.add_argument("--firmware-dir", type=Path,
                        help="Actions の firmware アーティファクトを展開したフォルダ")
    parser.add_argument("--set-id", help="既存セットID (32桁hex)。省略時は新規生成")
    parser.add_argument("--mode", choices=["ball", "pad", "off"],
                        default="ball", help="L/R のポインティングモード")
    parser.add_argument("--variant", choices=["trackpad", "trackball"],
                        help="旧指定。--mode の別名")
    parser.add_argument("--roles", default="dongle,L,R",
                        help="対象ロール (カンマ区切り)")
    parser.add_argument("--skip-flash", action="store_true",
                        help="UF2書き込みを省略し、ID注入だけ行う")
    parser.add_argument("--record", type=Path, default=Path("sets.jsonl"),
                        help="セット記録ファイル (JSONL)")
    args = parser.parse_args()

    if args.command == "derive":
        if not args.derive_id:
            parser.error("derive にはセットIDが必要です")
        set_id = bytes.fromhex(args.derive_id)
        print(json.dumps(derive(set_id), indent=2))
        return

    if args.set_id:
        set_id = bytes.fromhex(args.set_id)
        if len(set_id) != 16:
            raise SystemExit("セットIDは16バイト (32桁hex) です")
        print(f"既存セットIDを使用: {set_id.hex()}")
    else:
        set_id = secrets.token_bytes(16)
        print(f"新規セットIDを生成: {set_id.hex()}")
    expected = derive(set_id)
    print(f"指紋: {expected['fingerprint']}  "
          f"base0: {expected['base0']}  base1: {expected['base1']}  "
          f"prefix: {expected['prefix']}")

    if not args.skip_flash and not args.firmware_dir:
        raise SystemExit("--firmware-dir を指定するか --skip-flash を付けてください")

    mode = {"trackball": "ball", "trackpad": "pad"}.get(args.variant,
                                                         args.mode)
    roles = [r.strip() for r in args.roles.split(",") if r.strip()]
    done = []
    for role in roles:
        artifact = dict(ROLES)[role]
        print(f"\n=== {role} ({artifact}) ===")
        input(f"{role} をUSB接続して Enter を押してください...")
        before_ports = set(list_serial_ports().keys())
        if not args.skip_flash:
            flash_uf2(find_uf2(args.firmware_dir, artifact))
            before_ports = set()
        inject_and_verify(set_id.hex(), expected, before_ports,
                          None if role == "dongle" else mode)
        done.append(role)

    record = {
        "timestamp": datetime.now(timezone.utc).isoformat(),
        "set_id": set_id.hex(),
        "mode": mode,
        "roles_done": done,
        **expected,
    }
    with args.record.open("a", encoding="utf-8") as f:
        f.write(json.dumps(record, ensure_ascii=False) + "\n")
    print(f"\n完了。記録を {args.record} に追記しました。")
    print("3台とも同じセットIDになったので、互いにだけ接続するはずです。")


if __name__ == "__main__":
    main()
