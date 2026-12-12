# TSQL - L031 incorrectly triggers "Avoid using aliases in join condition" when no join present

Both queries should pass; the second only adds table alias `a`:

```sql
SELECT a.[hello]
FROM
    mytable AS a
```

It fails with `L031: Avoid using aliases in join condition`, but there is no join.
Dialect: TSQL. Version: sqlfluff 0.6.9, Python 3.6.9.

