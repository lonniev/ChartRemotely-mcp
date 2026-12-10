- tollbooth-dpyc 0.138.0 → 0.139.0. Ledger notarization is removed: the
  standard tools `notarize_ledger`, `get_notarization_proof` and
  `list_notarizations`, the modules `tollbooth.ots` and
  `tollbooth.tools.notarization`, the `ots_enabled` and `ots_calendars`
  arguments on `OperatorRuntime` and `TollboothConfig` (passing either now
  raises TypeError), and the empty `ots` extra. Schema preparation is
  version 7 and no longer creates the `anchors` table; existing tables,
  including `anchors`, are left in place. This operator never passed those
  arguments. The test stub for `fire_and_forget_notarize_if_stale` is gone
  with the method.
