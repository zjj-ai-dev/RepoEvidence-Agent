# Rectilinear grid does not allow Sequences as inputs

`RectilinearGrid` rejects Python sequences, although NumPy arrays are accepted:

```python
import pyvista as pv
pv.RectilinearGrid([0, 1], [0, 1], [0, 1])
```

Expected: coordinate sequences should be accepted like equivalent arrays.
Reported with pyvista 0.38.5, VTK 9.2.6, NumPy 1.24.2, Python 3.11.2.

