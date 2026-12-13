# suppress_invalid_tags=True 时，Dataset.to_json_dict 仍可能抛出异常

当 `IS` 字段包含 `2.0` 这样的值时，`Dataset.to_json_dict(suppress_invalid_tags=True)` 仍可能失败。
回溯显示 `Dataset.to_json_dict` 访问 `self[key]`，进而经过 `DataElement_from_raw` 和
`convert_IS_string`，触发 `TypeError: Could not convert value to integer without loss`。

预期：启用 `suppress_invalid_tags` 时，`to_json_dict` 应省略无效标签，而不是抛出异常。
环境：Python 3.7、pydicom 2.3。
