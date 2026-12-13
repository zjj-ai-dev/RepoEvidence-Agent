# 回归：n = 1 且 aoi > 90° 时 iam.physical 返回 nan

在 pvlib 0.9.5 中：

```python
import pvlib
pvlib.iam.physical(aoi=100, n=1)
```

返回 `nan`。预期结果是 `0`，与 pvlib <= 0.9.4 的行为一致。
环境：pvlib 0.9.5、pandas 1.5.3、Python 3.10.4。
