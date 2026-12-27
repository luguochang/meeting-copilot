# 言迹 Talktrace：资料库、笔记与会议跨模块串联审计及后台代码线索

> 版本：v1.0（2026-12-17）  
> 定位：验收方产品逻辑审计 + 给执行 AI 的前后端代码线索清单

---

## 一、核心结论：资料库“原来有用吗”？

**有用，而且后端能力已经非常完整，绝不是空壳；真正的问题是前端交互把它做成了“高门槛孤岛”，让普通用户完全感受不到它和会议之间的串联价值。**

后端已经具备一条完整的跨会议知识闭环：

```text
[外部文件 TXT/MD/DOCX/PDF] ──┐
[会中问答 / 选段 → 笔记]     ├──▶ [项目资料库（待确认 → 人工确认可用）]
[会后复盘 → 人工终稿]        ──┘              │
                                              ▼
                                 [项目状态：决策 / 待办 / 问题 + Wiki + 术语偏好]
                                              │
                                              ▼
                                 [下一场开会选择该项目]
                                 ├─ 会前：自动生成项目简报（上次决定 + 未完待办）
                                 ├─ 会中：AI 问答与助手直接引用项目资料（精确到页/段）
                                 └─ 会后：可发起核对，把新决定回写到项目候选
```

---

## 二、当前导致“系统割裂、逻辑难用”的 4 个核心断层

### 断层 1：概念叠罗汉 + 两层嵌套导航迷宫
- **现状**：侧栏有「会议记录」「笔记」「资料库」，开会页还有「本场附件」「会议目标」，而点进「资料库」后，第一层 Tab 是 `资料 | 项目状态与 Wiki | 术语与偏好`，点进「项目状态与 Wiki」又嵌套第二层 Tab `已确认事项 | 待审核候选 | 项目 Wiki | 后台核对任务`。
- **问题**：普通用户根本搞不清「本场附件」「笔记」「资料库」「项目状态」「术语偏好」的区别，不知道什么时候该点哪里。
- **重设计原则**：
  - 将「资料库」升级为统一的 **「项目与资料」工作空间**：以“项目”为第一主轴，右侧扁平一级导航展示 `概览与关联会议` / `项目资料` / `决策与待办` / `项目 Wiki` / `术语偏好`。
  - 明确 3 层心智模型：
    - **本场附件**：只跟当前这一场会走（临时参考）。
    - **笔记**：个人随手摘录/收藏的会中金句与问答（可一键沉淀进某个项目）。
    - **项目与资料**：跨多场会议长期沉淀的背景文档、共同决策、待办和项目 Wiki。

### 断层 2：会后沉淀门坎过高（“5 步迷宫”让用户以为入库没生效）
- **前端位置**：[ReviewProjectActions.tsx:20-48](file:///E:/project/study/codex/meeting-copilot/source/code/web_mvp/frontend_v2/src/features/review/ReviewProjectActions.tsx#L20-L48)
- **现状逻辑问题**：
  1. `ready` 条件硬编码要求 `document.source === "user_final" && document.userVersion > 0`——即使用户非常满意 AI 生成的纪要，**不点一次“编辑 → 保存”变成人工终稿，就不允许归档入库！**
  2. 归档入库后只生成“待确认草稿”，用户还得切到资料库页面 → 找到文档 → 再点一次“确认这一版可用”，下一场会才能引用。
  3. 同步项目决策还要另点一次“让 Pi 核对项目变化”，再切到“待审核候选”里点确认。
- **建议改造**：
  - 在复盘页提供「采纳当前纪要为终稿并归档到项目」的一键串联路径（后端仍严格保留版本记录与人工确认语义，不绕过安全底线，但把 4 次页面跳转收拢为 1 个清晰的引导抽屉）。

### 断层 3：缺少“项目 ↔ 历史会议”双向可见串联
- **现状**：
  - 首页「会议记录」列表里看不出某场会议归属哪个项目。
  - 在「资料库」里选中一个项目，**看不到属于这个项目的所有关联会议列表**（只能零散从某份资料的 `sourceMeetingId` 点进去）。
- **建议改造**：
  - 后端支持按 `project_id` 查关联会议（或从 `meeting_knowledge_context` 反查）；
  - 前端在首页会议行显示轻量项目标签，在项目空间直接列出「关联会议」，实现 **会议 ↔ 笔记 ↔ 项目资料 ↔ Wiki** 的真正双向穿梭。

### 断层 4：已定位的前后端数据安全与边界 Bug
1. **新建项目静默丢失未保存资料编辑**：
   - 前端：[KnowledgeLibrary.tsx:193, 235](file:///E:/project/study/codex/meeting-copilot/source/code/web_mvp/frontend_v2/src/features/knowledge-library/KnowledgeLibrary.tsx#L193) —— 点击「新建项目」直接调用 `openForm("project")` 未走 `guard()`，提交后执行 `setSelectedId(null)` 直接清掉未保存的资料草稿。
2. **笔记 700ms 自动保存窗口内跳转可能丢字**：
   - 前端：[NotesCenter.tsx:140-165, 306](file:///E:/project/study/codex/meeting-copilot/source/code/web_mvp/frontend_v2/src/features/notes/NotesCenter.tsx#L140-L165) —— 需在跳转前立即 flush 保存，而非只靠 700ms 防抖定时器。
3. **来源变更后的陈旧引用闭环**：
   - 当原会议文稿或笔记修改后，下游已入库资料会被标记 `sourceStatus = "needs_review"`，前端应在项目空间里集中给出“待复核提醒”，避免用户不知情地用旧资料开会。

---

## 三、后台代码线索索引（留给执行 AI 重构与串联改造使用）

以下文件均位于 `code/web_mvp/backend/meeting_copilot_web_mvp/`：

| 业务模块 | 后端核心文件 | 关键职责与联调线索 |
|---|---|---|
| **资料库（项目/目录/文档/版本/溯源）** | `knowledge_api.py` (19 KB)<br>`knowledge_repository.py` (43 KB)<br>`knowledge_jobs.py` (22 KB)<br>`knowledge_context.py` (10 KB)<br>`knowledge_invalidation.py` (11 KB) | 项目/文件夹/文档 CRUD、TXT/MD/DOCX/PDF 异步转换、版本确认、按 `span_id` 精确定位来源、`needs_review` 失效传播、会中/会前 `meeting_knowledge_context` 绑定。 |
| **项目状态与 Wiki** | `project_outcomes_api.py` (7 KB)<br>`project_outcomes.py` (37 KB)<br>`project_reconcile_api.py` (5 KB)<br>`project_reconcile_jobs.py` (25 KB)<br>`project_export_api.py` / `project_export.py` | 已确认决策/待办/问题、候选提议审核、自动生成项目 Wiki、Pi 核对任务、一键项目 ZIP 导出。 |
| **本场临时附件** | `meeting_materials_api.py` (14 KB)<br>`meeting_materials.py` (41 KB)<br>`meeting_material_jobs.py` (13 KB) | 会前/会中临时上传附件的解析与上下文注入（需在前端明确与“长期项目资料”的区分）。 |
| **术语与个人/项目偏好（Memory）** | `memory_api.py` (5 KB)<br>`user_memory.py` (24 KB)<br>`memory_candidates.py` (4 KB)<br>`memory_jobs.py` (23 KB) | 全局/项目级术语与偏好沉淀、候选确认。 |
| **笔记中心（Notes）** | `app.py:5487-5580`<br>`v2_persistence.py`（notes 表相关方法） | `/v2/notes` 列表/搜索/分页、从会中选段或问答创建笔记、绑定原文证据 `evidence`、支持通过 `SourceLibraryImport` 转入资料库。 |

> **给后续执行 AI 的要求**：在阶段 1（安全重构）拆解 `app.py` 时，将 `app.py:5487-5580` 的 Notes 路由独立抽至 `routers/notes.py`；在阶段 2 补齐「按项目反查关联会议」和「一键采纳终稿入库」API 衔接，彻底打通 **会议 ↔ 笔记 ↔ 项目资料 ↔ Wiki** 的一体化体验。
