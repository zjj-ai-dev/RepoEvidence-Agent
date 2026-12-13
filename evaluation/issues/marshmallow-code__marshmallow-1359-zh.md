# 3.0：DateTime 字段不能作为 List 或 Tuple 的内层字段

在 3.0.0rc8 到 3.0.0rc9 之间，`DateTime` 开始无法作为内层字段使用：

```python
from marshmallow import fields, Schema

class MySchema(Schema):
    times = fields.List(fields.DateTime())

MySchema()
```

回溯在 `fields.py` 的 `_bind_to_schema` 中结束，`getattr(schema.opts, self.SCHEMA_OPTS_VAR_NAME)`
触发 `AttributeError: 'List' object has no attribute 'opts'`。父字段似乎在未检查类型的情况下被当作 Schema。
