# Copyright (c) 2026 The ZMK Contributors
# SPDX-License-Identifier: MIT

zephyr_sources(src/boot_delay_hack.c)

# ローカル同梱のESBモジュール（badjeff版＋セットID改変）。
# GitHub Actionsがプライベートリポジトリを取得できない問題を避けるため、
# west.yml のプロジェクト参照ではなく同梱モジュールとして組み込む。
add_subdirectory(modules/zmk-feature-split-esb)
