/*
 * corne_psp_layers.h - single source of truth for the corne_psp layer indices.
 *
 * Included by both sides that must agree on "which layer is NAV":
 *   - config/corne_psp.keymap                      (#include "corne_psp_layers.h",
 *                                                   quoted include: same folder as the keymap)
 *   - config/boards/shields/corne_psp/corne_psp_display.c
 *                                                  (#include "../../../corne_psp_layers.h")
 *
 * The numbers must match the order of the layer nodes in the keymap's
 * `keymap { ... }` node (base_layer, alt_layer, alt_shift_layer, nav_layer,
 * fn_layer) - devicetree gives no way to reference a layer by name from C,
 * so if you reorder the layer nodes, update these values.
 */
#pragma once

#define CORNE_PSP_LAYER_BASE   0
#define CORNE_PSP_LAYER_ALT    1
#define CORNE_PSP_LAYER_ALTSH  2
#define CORNE_PSP_LAYER_NAV    3
#define CORNE_PSP_LAYER_FKEYS  4
#define CORNE_PSP_LAYER_COUNT  5
