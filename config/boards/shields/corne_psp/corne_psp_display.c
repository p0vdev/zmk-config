/*
 * corne_psp v2 custom OLED status screen (SSD1306 128x64, 1-bit)
 *
 * Layout:
 *   top:    battery icon + fill | battery percentage | output/profile + link dot
 *   middle: active layer name | joystick mode (POINTER / SCROLL)
 *   bottom: wide battery fill bar
 *   top-right: animated pixel-art spinning star (16x16 canvas, LVGL timer)
 *
 * Central (left) shows live battery/endpoint/layer state. Peripheral (right)
 * shows its own battery, split link state and a RIGHT label.
 */
#include <zephyr/kernel.h>
#include <zephyr/logging/log.h>
LOG_MODULE_DECLARE(zmk, CONFIG_ZMK_LOG_LEVEL);

#include <lvgl.h>
#include <stdio.h>
#include <string.h>

/* Layer indices are shared with config/corne_psp.keymap (one header, no second literal). */
#include "../../../corne_psp_layers.h"

#include <zmk/battery.h>
#include <zmk/display.h>
#include <zmk/event_manager.h>
#include <zmk/events/battery_state_changed.h>
#include <zmk/events/usb_conn_state_changed.h>
#include <zmk/usb.h>

#if !IS_ENABLED(CONFIG_ZMK_SPLIT) || IS_ENABLED(CONFIG_ZMK_SPLIT_ROLE_CENTRAL)
#define CORNE_PSP_CENTRAL 1
#include <zmk/ble.h>
#include <zmk/endpoints.h>
#include <zmk/keymap.h>
#include <zmk/events/ble_active_profile_changed.h>
#include <zmk/events/endpoint_changed.h>
#include <zmk/events/layer_state_changed.h>
#else
#define CORNE_PSP_CENTRAL 0
#include <zmk/split/bluetooth/peripheral.h>
#include <zmk/events/split_peripheral_status_changed.h>
#endif

#define CORNE_PSP_CANVAS_W 128
#define CORNE_PSP_CANVAS_H 64
#define CORNE_PSP_SPINNER_SIZE 16
#define CORNE_PSP_SPINNER_FRAMES 8
#define CORNE_PSP_SPINNER_X 110
#define CORNE_PSP_SPINNER_Y 1
#define CORNE_PSP_SPINNER_PERIOD_MS 130

#define CORNE_PSP_CANVAS_FORMAT LV_COLOR_FORMAT_L8
#define CORNE_PSP_CANVAS_BUF_SIZE                                                               \
    LV_CANVAS_BUF_SIZE(CORNE_PSP_CANVAS_W, CORNE_PSP_CANVAS_H,                                  \
                       LV_COLOR_FORMAT_GET_BPP(CORNE_PSP_CANVAS_FORMAT),                        \
                       LV_DRAW_BUF_STRIDE_ALIGN)
#define CORNE_PSP_SPINNER_BUF_SIZE                                                              \
    LV_CANVAS_BUF_SIZE(CORNE_PSP_SPINNER_SIZE, CORNE_PSP_SPINNER_SIZE,                          \
                       LV_COLOR_FORMAT_GET_BPP(CORNE_PSP_CANVAS_FORMAT),                        \
                       LV_DRAW_BUF_STRIDE_ALIGN)

/* 16x16 pixel-art spinning 4-point star, 8 frames (bit 15 = leftmost pixel) */
static const uint16_t spinner_frames[CORNE_PSP_SPINNER_FRAMES][CORNE_PSP_SPINNER_SIZE] = {
    {0x0000, 0x0180, 0x03C0, 0x03C0, 0x03C0, 0x03C0, 0x3FFC, 0x7FFE,
     0x7FFE, 0x3FFC, 0x03C0, 0x03C0, 0x03C0, 0x03C0, 0x0180, 0x0000},
    {0x0000, 0x00C0, 0x01E0, 0x01E0, 0x03E0, 0x3DE0, 0x7FD0, 0x7FFC,
     0x3FFE, 0x0BFE, 0x07BC, 0x07C0, 0x0780, 0x0780, 0x0300, 0x0000},
    {0x0000, 0x0060, 0x00F0, 0x01F0, 0x3DF0, 0x7FF0, 0x7FE0, 0x3FF8,
     0x1FFC, 0x07FE, 0x0FFE, 0x0FBC, 0x0F80, 0x0F00, 0x0600, 0x0000},
    {0x0000, 0x0000, 0x0070, 0x18F8, 0x3EF8, 0x3EF0, 0x3FF0, 0x1FC0,
     0x03F8, 0x0FFC, 0x0F7C, 0x1F7C, 0x1F18, 0x0E00, 0x0000, 0x0000},
    {0x0000, 0x0000, 0x0810, 0x1E78, 0x3E7C, 0x1FF8, 0x1FF8, 0x07E0,
     0x07E0, 0x1FF8, 0x1FF8, 0x3E7C, 0x1E78, 0x0810, 0x0000, 0x0000},
    {0x0000, 0x0000, 0x0E00, 0x1F18, 0x1F7C, 0x0F7C, 0x0FFC, 0x03F8,
     0x1FC0, 0x3FF0, 0x3EF0, 0x3EF8, 0x18F8, 0x0070, 0x0000, 0x0000},
    {0x0000, 0x0600, 0x0F00, 0x0F80, 0x0FBC, 0x0FFE, 0x07FE, 0x1FFC,
     0x3FF8, 0x7FE0, 0x7FF0, 0x3DF0, 0x01F0, 0x00F0, 0x0060, 0x0000},
    {0x0000, 0x0300, 0x0780, 0x0780, 0x07C0, 0x07BC, 0x0BFE, 0x3FFE,
     0x7FFC, 0x7FD0, 0x3DE0, 0x03E0, 0x01E0, 0x01E0, 0x00C0, 0x0000},
};

struct battery_status_state {
    uint8_t level;
    bool usb_present;
};

struct corne_psp_status_state {
    uint8_t battery;
    bool usb_present;
#if CORNE_PSP_CENTRAL
    struct zmk_endpoint_instance endpoint;
    int profile_index;
    bool profile_connected;
    zmk_keymap_layer_index_t layer_index;
    const char *layer_label;
#else
    bool peripheral_connected;
#endif
};

struct zmk_widget_corne_psp_status {
    lv_obj_t *obj;
    lv_obj_t *canvas;
    lv_obj_t *spinner;
    lv_timer_t *timer;
    uint8_t frame;
    uint8_t cbuf[CORNE_PSP_CANVAS_BUF_SIZE] __aligned(4);
    uint8_t sbuf[CORNE_PSP_SPINNER_BUF_SIZE] __aligned(4);
    struct corne_psp_status_state state;
};

static struct zmk_widget_corne_psp_status status_widget;

static void canvas_fill_rect(lv_obj_t *canvas, lv_color_t color, int32_t x, int32_t y, int32_t w,
                             int32_t h) {
    if (w <= 0 || h <= 0) {
        return;
    }
    lv_layer_t layer;
    lv_canvas_init_layer(canvas, &layer);

    lv_draw_rect_dsc_t dsc;
    lv_draw_rect_dsc_init(&dsc);
    dsc.bg_color = color;
    dsc.bg_opa = LV_OPA_COVER;

    lv_area_t area = {x, y, x + w - 1, y + h - 1};
    lv_draw_rect(&layer, &dsc, &area);

    lv_canvas_finish_layer(canvas, &layer);
}

static void canvas_draw_text(lv_obj_t *canvas, lv_color_t color, const lv_font_t *font,
                             lv_text_align_t align, int32_t x, int32_t y, int32_t w, int32_t h,
                             const char *text) {
    lv_layer_t layer;
    lv_canvas_init_layer(canvas, &layer);

    lv_draw_label_dsc_t dsc;
    lv_draw_label_dsc_init(&dsc);
    dsc.color = color;
    dsc.font = font;
    dsc.align = align;
    dsc.text = text;

    lv_area_t area = {x, y, x + w, y + h};
    lv_draw_label(&layer, &dsc, &area);

    lv_canvas_finish_layer(canvas, &layer);
}

static void draw_spinner(struct zmk_widget_corne_psp_status *widget) {
    if (widget->spinner == NULL) {
        return;
    }

    lv_layer_t layer;
    lv_canvas_init_layer(widget->spinner, &layer);

    lv_draw_rect_dsc_t bg_dsc;
    lv_draw_rect_dsc_init(&bg_dsc);
    bg_dsc.bg_color = lv_color_black();
    bg_dsc.bg_opa = LV_OPA_COVER;
    lv_area_t full = {0, 0, CORNE_PSP_SPINNER_SIZE - 1, CORNE_PSP_SPINNER_SIZE - 1};
    lv_draw_rect(&layer, &bg_dsc, &full);

    lv_draw_rect_dsc_t fg_dsc;
    lv_draw_rect_dsc_init(&fg_dsc);
    fg_dsc.bg_color = lv_color_white();
    fg_dsc.bg_opa = LV_OPA_COVER;

    const uint16_t *frame = spinner_frames[widget->frame % CORNE_PSP_SPINNER_FRAMES];
    for (int y = 0; y < CORNE_PSP_SPINNER_SIZE; y++) {
        uint16_t row = frame[y];
        int x = 0;
        while (x < CORNE_PSP_SPINNER_SIZE) {
            while (x < CORNE_PSP_SPINNER_SIZE && (row & (1u << (15 - x))) == 0) {
                x++;
            }
            int start = x;
            while (x < CORNE_PSP_SPINNER_SIZE && (row & (1u << (15 - x))) != 0) {
                x++;
            }
            if (x > start) {
                lv_area_t area = {start, y, x - 1, y};
                lv_draw_rect(&layer, &fg_dsc, &area);
            }
        }
    }

    lv_canvas_finish_layer(widget->spinner, &layer);
}

static void draw_main(struct zmk_widget_corne_psp_status *widget) {
    lv_obj_t *canvas = widget->canvas;
    if (canvas == NULL) {
        return;
    }

    const lv_color_t fg = lv_color_white();
    const lv_color_t bg = lv_color_black();
    const struct corne_psp_status_state *state = &widget->state;
    char text[16];

    uint8_t level = state->battery;
    if (level > 100) {
        level = 100;
    }

    canvas_fill_rect(canvas, bg, 0, 0, CORNE_PSP_CANVAS_W, CORNE_PSP_CANVAS_H);

    /* Battery icon with proportional fill: 24x12 outline at (2,3), nub at (26,6) */
    canvas_fill_rect(canvas, fg, 2, 3, 24, 12);
    canvas_fill_rect(canvas, bg, 3, 4, 22, 10);
    canvas_fill_rect(canvas, fg, 26, 6, 2, 6);
    int icon_fill = (level * 20 + 50) / 100;
    if (level > 0 && icon_fill < 2) {
        icon_fill = 2;
    }
    if (icon_fill > 20) {
        icon_fill = 20;
    }
    if (icon_fill > 0) {
        canvas_fill_rect(canvas, fg, 4, 5, icon_fill, 8);
    }

    /* Battery percentage text */
    /* '+' while USB power is present: on a nice_nano this usually means charging */
    snprintf(text, sizeof(text), "%u%%%s", (unsigned int)level, state->usb_present ? "+" : "");
    canvas_draw_text(canvas, fg, &lv_font_montserrat_14, LV_TEXT_ALIGN_LEFT, 30, 1, 40, 16,
                     text);

    /* Endpoint / split status text + link indicator dot */
#if CORNE_PSP_CENTRAL
    bool link_up = false;
    switch (state->endpoint.transport) {
    case ZMK_TRANSPORT_USB:
        strcpy(text, "USB");
        link_up = true;
        break;
    case ZMK_TRANSPORT_BLE:
        snprintf(text, sizeof(text), "BLE%d", state->profile_index + 1);
        link_up = state->profile_connected;
        break;
    default:
        strcpy(text, "OFF");
        link_up = false;
        break;
    }
    canvas_draw_text(canvas, fg, &lv_font_montserrat_10, LV_TEXT_ALIGN_RIGHT, 70, 4, 31, 12,
                     text);
#else
    bool link_up = state->peripheral_connected;
    canvas_draw_text(canvas, fg, &lv_font_montserrat_10, LV_TEXT_ALIGN_RIGHT, 70, 4, 31, 12,
                     "SPLIT");
#endif
    if (link_up) {
        canvas_fill_rect(canvas, fg, 103, 7, 4, 4);
    } else {
        canvas_fill_rect(canvas, fg, 103, 7, 4, 4);
        canvas_fill_rect(canvas, bg, 104, 8, 2, 2);
    }

    /* Divider */
    canvas_fill_rect(canvas, fg, 2, 18, 124, 1);

    /* Layer name + joystick mode / peripheral role */
#if CORNE_PSP_CENTRAL
    const char *layer = state->layer_label;
    if (layer == NULL || layer[0] == '\0') {
        snprintf(text, sizeof(text), "L%u", (unsigned int)state->layer_index);
        layer = text;
    }
    canvas_draw_text(canvas, fg, &lv_font_montserrat_16, LV_TEXT_ALIGN_LEFT, 2, 23, 66, 20,
                     layer);
    const char *mode = (zmk_keymap_layer_active(CORNE_PSP_LAYER_NAV) ||
                        zmk_keymap_layer_active(CORNE_PSP_LAYER_ALT))
                           ? "SCROLL"
                           : "POINTER";
    canvas_draw_text(canvas, fg, &lv_font_montserrat_10, LV_TEXT_ALIGN_RIGHT, 68, 29, 57, 12,
                     mode);
#else
    canvas_draw_text(canvas, fg, &lv_font_montserrat_16, LV_TEXT_ALIGN_LEFT, 2, 23, 66, 20,
                     "RIGHT");
    canvas_draw_text(canvas, fg, &lv_font_montserrat_10, LV_TEXT_ALIGN_RIGHT, 68, 29, 57, 12,
                     link_up ? "LINKED" : "WAIT");
#endif

    /* Wide battery fill bar at bottom: 124x10 outline at (2,48) */
    canvas_fill_rect(canvas, fg, 2, 48, 124, 10);
    canvas_fill_rect(canvas, bg, 3, 49, 122, 8);
    int bar_fill = (level * 120 + 50) / 100;
    if (level > 0 && bar_fill < 2) {
        bar_fill = 2;
    }
    if (bar_fill > 120) {
        bar_fill = 120;
    }
    if (bar_fill > 0) {
        canvas_fill_rect(canvas, fg, 4, 50, bar_fill, 6);
    }
}

static void set_battery_status(struct zmk_widget_corne_psp_status *widget,
                               struct battery_status_state state) {
    widget->state.battery = state.level;
    widget->state.usb_present = state.usb_present;
    draw_main(widget);
}

static void battery_status_update_cb(struct battery_status_state state) {
    set_battery_status(&status_widget, state);
}

static struct battery_status_state battery_status_get_state(const zmk_event_t *eh) {
    const struct zmk_battery_state_changed *ev = as_zmk_battery_state_changed(eh);
    return (struct battery_status_state){
        .level = (ev != NULL) ? ev->state_of_charge : zmk_battery_state_of_charge(),
#if IS_ENABLED(CONFIG_USB_DEVICE_STACK)
        .usb_present = zmk_usb_is_powered(),
#else
        .usb_present = false,
#endif
    };
}

ZMK_DISPLAY_WIDGET_LISTENER(widget_battery_status, struct battery_status_state,
                            battery_status_update_cb, battery_status_get_state)
ZMK_SUBSCRIPTION(widget_battery_status, zmk_battery_state_changed);
#if IS_ENABLED(CONFIG_USB_DEVICE_STACK)
ZMK_SUBSCRIPTION(widget_battery_status, zmk_usb_conn_state_changed);
#endif

#if CORNE_PSP_CENTRAL

struct output_status_state {
    struct zmk_endpoint_instance endpoint;
    int profile_index;
    bool profile_connected;
};

static void set_output_status(struct zmk_widget_corne_psp_status *widget,
                              struct output_status_state state) {
    widget->state.endpoint = state.endpoint;
    widget->state.profile_index = state.profile_index;
    widget->state.profile_connected = state.profile_connected;
    draw_main(widget);
}

static void output_status_update_cb(struct output_status_state state) {
    set_output_status(&status_widget, state);
}

static struct output_status_state output_status_get_state(const zmk_event_t *eh) {
    return (struct output_status_state){
        .endpoint = zmk_endpoint_get_selected(),
        .profile_index = zmk_ble_active_profile_index(),
        .profile_connected = zmk_ble_active_profile_is_connected(),
    };
}

ZMK_DISPLAY_WIDGET_LISTENER(widget_output_status, struct output_status_state,
                            output_status_update_cb, output_status_get_state)
ZMK_SUBSCRIPTION(widget_output_status, zmk_endpoint_changed);
#if IS_ENABLED(CONFIG_USB_DEVICE_STACK)
ZMK_SUBSCRIPTION(widget_output_status, zmk_usb_conn_state_changed);
#endif
#if IS_ENABLED(CONFIG_ZMK_BLE)
ZMK_SUBSCRIPTION(widget_output_status, zmk_ble_active_profile_changed);
#endif

struct layer_status_state {
    zmk_keymap_layer_index_t index;
    const char *label;
};

static void set_layer_status(struct zmk_widget_corne_psp_status *widget,
                             struct layer_status_state state) {
    widget->state.layer_index = state.index;
    widget->state.layer_label = state.label;
    draw_main(widget);
}

static void layer_status_update_cb(struct layer_status_state state) {
    set_layer_status(&status_widget, state);
}

static struct layer_status_state layer_status_get_state(const zmk_event_t *eh) {
    zmk_keymap_layer_index_t index = zmk_keymap_highest_layer_active();
    return (struct layer_status_state){
        .index = index,
        .label = zmk_keymap_layer_name(zmk_keymap_layer_index_to_id(index)),
    };
}

ZMK_DISPLAY_WIDGET_LISTENER(widget_layer_status, struct layer_status_state,
                            layer_status_update_cb, layer_status_get_state)
ZMK_SUBSCRIPTION(widget_layer_status, zmk_layer_state_changed);

#else /* peripheral */

struct peripheral_status_state {
    bool connected;
};

static void set_peripheral_status(struct zmk_widget_corne_psp_status *widget,
                                  struct peripheral_status_state state) {
    widget->state.peripheral_connected = state.connected;
    draw_main(widget);
}

static void peripheral_status_update_cb(struct peripheral_status_state state) {
    set_peripheral_status(&status_widget, state);
}

static struct peripheral_status_state peripheral_status_get_state(const zmk_event_t *eh) {
    return (struct peripheral_status_state){
        .connected = zmk_split_bt_peripheral_is_connected(),
    };
}

ZMK_DISPLAY_WIDGET_LISTENER(widget_peripheral_status, struct peripheral_status_state,
                            peripheral_status_update_cb, peripheral_status_get_state)
ZMK_SUBSCRIPTION(widget_peripheral_status, zmk_split_peripheral_status_changed);

#endif /* CORNE_PSP_CENTRAL */

static void spinner_timer_cb(lv_timer_t *timer) {
    (void)timer;
    status_widget.frame = (status_widget.frame + 1) % CORNE_PSP_SPINNER_FRAMES;
    draw_spinner(&status_widget);
}

int zmk_widget_corne_psp_status_init(struct zmk_widget_corne_psp_status *widget,
                                     lv_obj_t *parent) {
    memset(widget, 0, sizeof(*widget));

    widget->obj = lv_obj_create(parent);
    lv_obj_remove_style_all(widget->obj); /* full-bleed canvas host: no theme frame/padding */
    lv_obj_remove_flag(widget->obj, LV_OBJ_FLAG_SCROLLABLE); /* never scroll the status screen */
    lv_obj_set_size(widget->obj, CORNE_PSP_CANVAS_W, CORNE_PSP_CANVAS_H);
    lv_obj_align(widget->obj, LV_ALIGN_TOP_LEFT, 0, 0);

    widget->canvas = lv_canvas_create(widget->obj);
    lv_obj_align(widget->canvas, LV_ALIGN_TOP_LEFT, 0, 0);
    lv_canvas_set_buffer(widget->canvas, widget->cbuf, CORNE_PSP_CANVAS_W, CORNE_PSP_CANVAS_H,
                         CORNE_PSP_CANVAS_FORMAT);

    widget->spinner = lv_canvas_create(widget->obj);
    lv_obj_align(widget->spinner, LV_ALIGN_TOP_LEFT, CORNE_PSP_SPINNER_X, CORNE_PSP_SPINNER_Y);
    lv_canvas_set_buffer(widget->spinner, widget->sbuf, CORNE_PSP_SPINNER_SIZE,
                         CORNE_PSP_SPINNER_SIZE, CORNE_PSP_CANVAS_FORMAT);

    widget->frame = 0;

    widget_battery_status_init();
#if CORNE_PSP_CENTRAL
    widget_output_status_init();
    widget_layer_status_init();
#else
    widget_peripheral_status_init();
#endif

    draw_spinner(widget);
    widget->timer = lv_timer_create(spinner_timer_cb, CORNE_PSP_SPINNER_PERIOD_MS, NULL);
    if (widget->timer != NULL) {
        lv_timer_set_repeat_count(widget->timer, -1);
    }

    return 0;
}

lv_obj_t *zmk_widget_corne_psp_status_obj(struct zmk_widget_corne_psp_status *widget) {
    return widget->obj;
}

lv_obj_t *zmk_display_status_screen(void) {
    lv_obj_t *screen = lv_obj_create(NULL);
    zmk_widget_corne_psp_status_init(&status_widget, screen);
    lv_obj_align(zmk_widget_corne_psp_status_obj(&status_widget), LV_ALIGN_TOP_LEFT, 0, 0);
    return screen;
}
