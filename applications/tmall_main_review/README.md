# 天猫主图组合审核

## 输入与输出

- 应用标识为 `plugin_tmall_main_review`。
- **输入**　`paths` 与主图排序一致，文件须在授权素材目录内。
- **输出**　先检查 `ok`。`selected`、`excluded`、`count`、`errors`、`failed_step`。排序失败时没有比例检查结果。
- **交接与写入**　先排序再将选中的图片按电脑主图校验。成功时 `failed_step` 为空，失败时指出具体步骤。

