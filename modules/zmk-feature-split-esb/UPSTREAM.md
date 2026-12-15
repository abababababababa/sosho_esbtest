# Upstream / ローカル改変について

このディレクトリは [badjeff/zmk-feature-split-esb](https://github.com/badjeff/zmk-feature-split-esb)
のローカル同梱コピーです。GitHub Actions がプライベートリポジトリを
取得できないため、west.yml のプロジェクト参照ではなく sosho リポジトリ内
モジュールとして組み込んでいます。

- 取り込み元コミット: `63800890d4e739fc6462fdc18ae1352ff0db20d6`（2026-12-03）
- 取り込み日: 2026-12-15
- 上流の `config/west.yml`（west マニフェスト）は同梱していません。
  sdk-nrf（badjeff の `v3.1-branch+zmk-fixes`）等は sosho 側の
  `config/west.yml` で従来通り取得します。
- 各ファイルの著作権表示と `SPDX-License-Identifier` は保持しています。
  上流 README の通り、MIT（ZMK由来）と `LicenseRef-Nordic-5-Clause`
  （NCS由来）が混在します。公開・販売の前に依存先全体
  （ZMK / Zephyr / NCS / nrfxlib 等）のライセンス表示を整備すること。

## ローカル改変（セットID）

製造時に注入するセットID（16バイト）から ESB アドレスを導出し、
セットごとに異なるアドレスで通信するための改変です。

- 追加: `src/split/esb/set_id.c` / `set_id.h`
  - Zephyr Settings の `esb/set_id` に magic + version + ID + CRC16 で保存
  - 起動時に SHA-256（ドメイン文字列 `zmk-esb-set-id-v1`）で
    base0 / base1 / prefix を導出し、DTS 由来のグローバルを上書き
  - USB CDC シェルコマンド `esb show` / `esb set-id <32桁hex>` /
    `esb clear-id`（反映は再起動）
- 変更: `src/split/esb/app_esb.c` / `app_esb.h`
  - `zmk_split_esb_init()` 冒頭でセットIDを読み込んで適用
  - アドレス用グローバルと prefix 長を extern 公開
  - セットID必須設定時に未注入なら ESB を開始しない
- 変更: `src/split/esb/Kconfig`
  - `ZMK_SPLIT_ESB_SET_ID`（デフォルト有効、SETTINGS を select）
  - `ZMK_SPLIT_ESB_SET_ID_REQUIRE_PROVISIONED`（製品用、デフォルト無効）
- 変更: `src/split/esb/CMakeLists.txt`（set_id.c の追加）

nRF5340 の app/net コア間 RPC には導出アドレスを載せていないため、
セットIDは現状 nRF52 系のみ対応です。
