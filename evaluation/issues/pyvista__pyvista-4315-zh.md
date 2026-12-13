# RectilinearGrid 不接受 Python 序列作为输入

`RectilinearGrid` 会拒绝 Python 序列输入，但接受 NumPy 数组：

```python
import pyvista as pv
pv.RectilinearGrid([0, 1], [0, 1], [0, 1])
```

预期：坐标序列应当和等价的数组一样被接受。
报告环境：pyvista 0.38.5、VTK 9.2.6、NumPy 1.24.2、Python 3.11.2。
