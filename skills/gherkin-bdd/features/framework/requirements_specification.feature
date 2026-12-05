# language: zh-CN
@ct-module=framework
@ct-source=skills/capability-twin-orchestrator/scripts/requirements_spec.py
功能: 用户诉求必须经业务分析差距分析后形成可追溯需求规格
  作为 业务分析师
  我希望 用户原话逐条转化为可验收规格
  以便 开发不需要回问需求就能实现与验收

  @ct-id=SCN-FWK-006 @ct-unit=CU-FWK-006 @ct-gate=G2 @ct-priority=P0
  @ct-source=skills/capability-twin-orchestrator/scripts/requirements_spec.py
  场景: 用户诉求原文进入业务分析并保留可追溯编号
    假如 用户提出一条自然语言诉求
    而且 诉求中没有明确行业或地区
    当 编排器启动需求规格链路
    那么 业务分析条目保留诉求原话并生成稳定诉求编号
    而且 未提供的上下文被标为未指定而不猜测

  @ct-id=SCN-FWK-007 @ct-unit=CU-FWK-007 @ct-gate=G2 @ct-priority=P0
  @ct-source=skills/capability-twin-orchestrator/scripts/requirements_spec.py
  场景: 差距分析必须逐条对齐业务分析条目
    假如 业务分析已经给出 BA 编号列表
    而且 其中部分条目需要定制
    当 差距分析引用列表之外的条目或跳过条目
    那么 跨产物一致性判定为失败
    而且 需求规格链路不得声明完成

  @ct-id=SCN-FWK-008 @ct-unit=CU-FWK-008 @ct-gate=G2 @ct-priority=P0
  @ct-source=skills/capability-twin-orchestrator/scripts/requirements_spec.py
  场景: 每个需要定制的差距都必须有可验收规格
    假如 差距分析中存在需要定制的条目
    当 需求规格缺少其中一个条目的验收用例
    那么 规格产物结构判定为失败
    而且 该步骤状态保持为待凭据且工作流结论不返回完成状态

  @ct-id=SCN-FWK-009 @ct-unit=CU-FWK-009 @ct-gate=G2 @ct-priority=P1
  @ct-source=skills/capability-twin-orchestrator/scripts/requirements_spec.py
  场景: 未替换占位符不得进入需求规格产物
    假如 业务分析或需求规格文档仍含占位符
    当 步骤证据提交到门禁
    那么 产物结构校验判定为失败
    而且 该步骤状态保持为待凭据且工作流结论不返回完成状态
