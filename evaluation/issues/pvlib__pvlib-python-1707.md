# regression: iam.physical returns nan for aoi > 90° when n = 1

For pvlib 0.9.5:

```python
import pvlib
pvlib.iam.physical(aoi=100, n=1)
```

returns `nan`. The expected result is `0`, as it was for pvlib <= 0.9.4.
Environment: pvlib 0.9.5, pandas 1.5.3, Python 3.10.4.

