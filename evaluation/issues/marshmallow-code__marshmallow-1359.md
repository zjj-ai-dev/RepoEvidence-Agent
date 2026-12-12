# 3.0: DateTime fields cannot be used as inner field for List or Tuple fields

Between 3.0.0rc8 and 3.0.0rc9, `DateTime` started failing as an inner field:

```python
from marshmallow import fields, Schema

class MySchema(Schema):
    times = fields.List(fields.DateTime())

MySchema()
```

The traceback ends in `fields.py` while `_bind_to_schema` evaluates
`getattr(schema.opts, self.SCHEMA_OPTS_VAR_NAME)`: `AttributeError: 'List'
object has no attribute 'opts'`. A parent field appears to be treated as a
Schema without checking its type.

