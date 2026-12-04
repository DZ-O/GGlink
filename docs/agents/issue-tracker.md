# 事项跟踪

GGlink 使用本地 Markdown 记录规格与工单。按功能在 `.scratch/<feature-slug>/` 下组织文件，需要写入时创建对应目录。

- 功能规格保存在 `.scratch/<feature-slug>/spec.md`。
- 每张工单单独保存在 `.scratch/<feature-slug>/issues/<NN>-<slug>.md`，目录内从 `01` 起编号。用 `Blocked by: 01, 02` 记录同功能下的前置工单。
- 为实施工单分诊时，将 `Status:` 和 `Category:` 写在文件开头附近，取值见[分诊标签](triage-labels.md)。在文件末尾的 `## Comments` 中追加处理记录。
- 按用户请求发布规格或工单时，写入上述对应路径。读取工单时使用给定路径，或在对应功能目录内按编号查找。

## Wayfinder 决策工单

- 将索引保存在 `.scratch/<effort>/map.md`，子工单按相同编号规则保存在该目录的 `issues/` 下。
- 在子工单中用 `Type:` 记录 `research`、`prototype`、`grilling` 或 `task`，用 `Blocked by:` 记录前置工单。
- 从尚未领取且前置工单均已解决的工单中，领取编号最小的一张，开始前写入 `Status: claimed`。解决后将结论追加到 `## Answer`，更新为 `Status: resolved`，并将结论摘要和工单链接补入索引。
