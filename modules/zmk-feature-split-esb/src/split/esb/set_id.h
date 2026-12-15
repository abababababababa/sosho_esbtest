/*
 * Copyright (c) 2026 The ZMK Contributors
 * SPDX-License-Identifier: MIT
 *
 * Per-set ESB address derivation from a provisioned set ID.
 * Local addition on top of badjeff/zmk-feature-split-esb; see UPSTREAM.md.
 */

#ifndef __ZMK_SPLIT_ESB_SET_ID_H
#define __ZMK_SPLIT_ESB_SET_ID_H

#include <stdbool.h>

/*
 * Load the provisioned set ID from Zephyr Settings (explicitly, since the
 * ESB transport is initialised from SYS_INIT(APPLICATION), before main()
 * and therefore before ZMK's own settings_load()), derive the ESB
 * addresses from it and overwrite the DTS-provided globals in app_esb.c.
 *
 * Returns 0 when a valid set ID was applied, -ENOENT when no valid set ID
 * is provisioned (DTS addresses are left untouched), or another negative
 * errno on storage errors.
 */
int zmk_split_esb_set_id_load_and_apply(void);

/* True when a valid set ID is stored (may differ from the applied one
 * until the next reboot). */
bool zmk_split_esb_set_id_provisioned(void);

#endif /* __ZMK_SPLIT_ESB_SET_ID_H */
