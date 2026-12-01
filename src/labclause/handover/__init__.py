"""交班批次裁定包。

子模块：

- :mod:`labclause.handover.contracts`：签准状态、规程/手续标识与要求断言解析。
- :mod:`labclause.handover.conflicts`：现行条文冲突检测与撤销引用防护。
- :mod:`labclause.handover.adjudication`：逐条修订的交班生效裁定与报告。
- :mod:`labclause.handover.service`：裁定与检索/问答回执的对照汇总。

包初始化保持空导入，避免 ``handbook_revisions.selection`` 与裁定层之间的循环导入；
使用方直接导入对应子模块。
"""
