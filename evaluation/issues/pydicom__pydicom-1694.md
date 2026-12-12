# Dataset.to_json_dict can still generate exceptions when suppress_invalid_tags=True

`Dataset.to_json_dict(suppress_invalid_tags=True)` can still fail when an `IS`
field contains a value such as `2.0`. The traceback shows `Dataset.to_json_dict`
accessing `self[key]`, which leads through `DataElement_from_raw` and
`convert_IS_string` to `TypeError: Could not convert value to integer without
loss`.

Expected: `to_json_dict` should omit invalid tags rather than throw when
`suppress_invalid_tags` is enabled. Environment: Python 3.7, pydicom 2.3.

