# L031 在没有 JOIN 时错误触发“连接条件中避免使用别名”

下面两条查询都应该通过。第二条只是在表名后增加了别名 `a`：

```sql
SELECT a.[hello]
FROM
    mytable AS a
```

查询失败并报告 `L031: Avoid using aliases in join condition`，但语句中没有 JOIN。
方言：TSQL。版本：sqlfluff 0.6.9，Python 3.6.9。
