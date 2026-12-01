# Issue tracker

规格和工单发布到 `haneball17/hiro-gakumas-hero` 的 GitHub Issues。使用 `gh`，每条工单命令显式加 `--repo haneball17/hiro-gakumas-hero`。

- 新建用 `gh issue create --title ... --body-file ...`。查看用 `gh issue view`，列出或筛选用 `gh issue list`。
- 评论用 `gh issue comment --body-file ...`，调整标签用 `gh issue edit --add-label` 或 `--remove-label`。关闭时先记录原因，再用 `gh issue close`。
- 用 `--parent` 或 `--add-sub-issue` 维护父子工单，用 `--blocked-by` 或 `--add-blocked-by` 维护依赖。判断工单能否开始时，只计仍开启的阻塞工单。
- Wayfinder 用带 `wayfinder:map` 标签的 issue 记录路线图，并按路线图顺序领取首个未分配、未阻塞的开放子工单。领取时指派自己，完成后在子工单记录结论、关闭工单，再把链接补到路线图。

**PRs as a request surface: no.**
