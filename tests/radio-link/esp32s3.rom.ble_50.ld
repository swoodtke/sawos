/* A knock-out script as IDF links when `CONFIG_BT_CTRL_RUN_IN_FLASH_ONLY` is
 * on: a feature switched off points its handler at 0x4000_0000.
 * `radio_link_mutant_ble_script` adds it to the radio's scripts; the check must
 * refuse the link. */
f_hci_le_set_ext_adv_param_cmd_handler = 0x40000000;
