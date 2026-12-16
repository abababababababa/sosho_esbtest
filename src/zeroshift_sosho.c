// SPDX-License-Identifier: MIT
#include <errno.h>
#include <string.h>
#include <zephyr/device.h>
#include <zephyr/shell/shell.h>
#include <zeroshift/profile.h>

// 0: なし 1: ボール 2: パッド
#define MODE_OFF 0
#define MODE_BALL 1
#define MODE_PAD 2

static const char *mode_name(uint8_t mode) {
    switch (mode) {
    case MODE_BALL:
        return "ball";
    case MODE_PAD:
        return "pad";
    default:
        return "off";
    }
}

bool zeroshift_mode_supported(size_t slot, uint8_t mode) {
    return slot == 0 && mode <= MODE_PAD;
}

static int start(const struct device *bus, const struct device *dev) {
    int err = device_init(bus);
    if (err && err != -EALREADY) {
        return err;
    }
    err = device_init(dev);
    return err == -EALREADY ? 0 : err;
}

int zeroshift_start_mode(size_t slot, uint8_t mode) {
    if (slot != 0) {
        return -EINVAL;
    }
    if (mode == MODE_BALL) {
        return start(DEVICE_DT_GET(DT_NODELABEL(spi1)), DEVICE_DT_GET(DT_NODELABEL(trackball)));
    }
    if (mode == MODE_PAD) {
        return start(DEVICE_DT_GET(DT_NODELABEL(spi0)), DEVICE_DT_GET(DT_NODELABEL(glidepoint)));
    }
    return -EINVAL;
}

static int cmd_show(const struct shell *sh, size_t argc, char **argv) {
    struct zeroshift_state state;
    int err = zeroshift_profile(NULL, &state);
    if (err) {
        shell_error(sh, "err %d", err);
        return err;
    }
    shell_print(sh, "saved: %s", mode_name(state.saved[0]));
    shell_print(sh, "active: %s", mode_name(state.active[0]));
    return 0;
}

static int cmd_set(const struct shell *sh, size_t argc, char **argv) {
    uint8_t mode;
    if (!strcmp(argv[1], "ball")) {
        mode = MODE_BALL;
    } else if (!strcmp(argv[1], "pad")) {
        mode = MODE_PAD;
    } else if (!strcmp(argv[1], "off")) {
        mode = MODE_OFF;
    } else {
        shell_error(sh, "ball / pad / off");
        return -EINVAL;
    }
    struct zeroshift_state state;
    int err = zeroshift_profile(&mode, &state);
    if (err) {
        shell_error(sh, "err %d", err);
        return err;
    }
    shell_print(sh, "saved: %s (reboot to apply)", mode_name(state.saved[0]));
    return 0;
}

SHELL_STATIC_SUBCMD_SET_CREATE(zeroshift_cmds,
                               SHELL_CMD(show, NULL, "show mode", cmd_show),
                               SHELL_CMD_ARG(set, NULL, "set ball|pad|off", cmd_set, 2, 0),
                               SHELL_SUBCMD_SET_END);
SHELL_CMD_REGISTER(zeroshift, &zeroshift_cmds, "pointing mode", NULL);
