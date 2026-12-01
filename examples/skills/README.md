# 样例 Skill 包

本目录存放**声明式 Skill 包**样例（格式说明见 [skills/package.py](../../backend/dmf_agent/skills/package.py)
与改造记录 2026-09-30 / 2026-10-02 节）。

## 现有样例

| 包 | 说明 |
|---|---|
| `metric_analysis_toolkit/` | 指标深度分析工具包：`execute_query` → `analysis_trend` / `analysis_anomaly` / `analysis_pareto` 三步分析 → `retrieve_knowledge`（**optional 步骤**，RAG 未配置时自动跳过不中止），正文写死输出纪律（noise 不编造原因、数值照抄、相关不因果）。 |

## 打包与上传

```bash
./examples/skills/package.sh                            # 打包全部样例
./examples/skills/package.sh metric_analysis_toolkit    # 只打包一个
# 产物：examples/skills/dist/<name>.zip
```

上传：管理面「插件」页（PluginsPanel）→ 上传 Skill 包（`POST /api/v1/plugins/skills/upload`，
需 admin）→ 选中 `dist/<name>.zip`。后端会走全部门禁：后缀 → 大小 → 解压安全预遍历 →
文件数/总大小 → 逐文本文件分级扫描 → 包解析 → 工具白名单；任一不过即 400 且不落库。

## 编写新样例包

在 `examples/skills/` 下新建目录，放入 `SKILL.md`（YAML frontmatter + 正文），被引用的
脚本放 `scripts/`。`steps` 可用工具（均经 Harness 白名单/权限/预算治理）：

- `execute_query`（取数）/ `retrieve_knowledge`（RAG 召回）/ `analyze_data`（基础统计）/
- `run_analysis`（**11 个分析模型**：trend / anomaly / correlation / regression / forecast /
  pareto / compare / stats / distribution / cohort / funnel，参数见
  `backend/dmf_agent/analysis/base.py` 各模型 `input_schema`）/
- `run_skill_script`（包内 `.py/.sh` 独立子进程沙箱执行）/ `mcp_tool`（已注册 MCP Server）。

步骤间传值用 `${inputs.xxx}` / `${steps.N.result}` 占位符；步骤可标 `optional: true`——
失败跳过并继续（trace 记 error），不中止整包。

## 注意事项

- 包内脚本运行在**无 shell、剥离全部 `DMF_*` 环境变量**的沙箱子进程里，没有内核级网络隔离，
  不要放依赖外网调用的逻辑；
- 正文（给 LLM 的指令）会被沙箱 `SandboxCheck.scan_text` 扫描，避免注入类表述；
- `dist/` 是打包产物目录，勿提交（或按团队惯例 gitignore）。
