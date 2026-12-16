# Copyright (c) 2026 The ZMK Contributors
# SPDX-License-Identifier: MIT

zephyr_sources(src/boot_delay_hack.c)
zephyr_sources_ifdef(CONFIG_ZMK_ZEROSHIFT src/zeroshift_sosho.c)

# ESBモジュールはローカル同梱
add_subdirectory(modules/zmk-feature-split-esb)
