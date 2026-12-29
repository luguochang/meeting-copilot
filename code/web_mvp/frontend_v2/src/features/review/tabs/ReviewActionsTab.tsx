import { History, Pencil, Plus, Trash2, X } from "lucide-react";
import { needsSource } from "../reviewJobs";
import { decisionConfirmationLabel } from "../reviewDocumentValues";
import { normalizedTextKey } from "../minutesActions";
import { DocumentHistory } from "../StructuredRevisionHistory";
import type { ReviewModel } from "../useReviewModel";

type ActionsProps = Pick<ReviewModel, "props" | "status" | "editors" | "history" | "navigation">;

function availability({ props, editors, status }: ActionsProps) {
  const { state } = props;
  const { decisionsEditor, actionsEditor, risksEditor, keptSuggestions, reviewQuestions } = editors;
  const { minutesJob, qualityPaused, minutesRunning, minutesJobFailed } = status;
  const hasDecisionContent = decisionsEditor.draft.length > 0 || actionsEditor.draft.length > 0 || keptSuggestions.length > 0;
  const hasRiskContent = risksEditor.draft.length > 0 || reviewQuestions.length > 0;
  const actionUnavailable = !hasDecisionContent && !state.minutes && !state.documents?.minutes
      ? qualityPaused
      ? { className: "inline-warning", text: "识别语义质量不足，决策与行动项提取已暂停。" }
      : needsSource(minutesJob) ? { className: "review-empty", text: "原文不足，请先核对会议文字。" }
      : minutesJobFailed
        ? { className: "review-empty", text: "决策与行动项暂未生成，请从页面顶部重试会议纪要。" }
        : { className: "review-empty", text: minutesRunning ? "会议纪要正在生成，完成后显示决策与行动项。" : "会议纪要尚未就绪，决策与行动项暂未提取；可在复盘中查看任务状态。" }
    : null;
  const riskUnavailable = !hasRiskContent && !state.minutes && !state.documents?.minutes
      ? qualityPaused
      ? { className: "inline-warning", text: "识别语义质量不足，风险与待确认问题提取已暂停。" }
      : needsSource(minutesJob) ? { className: "review-empty", text: "原文不足，请先核对会议文字。" }
      : minutesJobFailed
        ? { className: "review-empty", text: "风险与待确认问题暂未生成，请从页面顶部重试会议纪要。" }
        : { className: "review-empty", text: minutesRunning ? "会议纪要正在生成，完成后显示风险与待确认问题。" : "会议纪要尚未就绪，风险与待确认问题暂未提取；可在复盘中查看任务状态。" }
    : null;
  return { actionUnavailable, riskUnavailable, hasDecisionContent, hasRiskContent };
}

function FactsHeading({ editors, history }: ActionsProps) {
  const { decisionsEditor, actionsEditor, risksEditor, toggleFactsEditing, factsEditing } = editors;
  const { showDocumentRevisions } = history;
  return (
    <>
      <div className="facts-heading">
        <div><span className="section-kicker">会议结果</span><h2>决策与待办</h2></div>
        <div className="document-heading-actions">
          <button className="icon-button icon-button--small" type="button" onClick={() => void showDocumentRevisions("decisions")} aria-label="查看决策版本历史" title="决策版本历史">
            <History size={15} />
          </button>
          <button className="icon-button icon-button--small" type="button" onClick={() => void showDocumentRevisions("action_items")} aria-label="查看行动项版本历史" title="行动项版本历史">
            <History size={15} />
          </button>
          <button
            className="secondary-button compact-button"
            type="button"
            onClick={() => void toggleFactsEditing()}
            disabled={[decisionsEditor.saveState, actionsEditor.saveState, risksEditor.saveState].includes("saving")}
          >
            {factsEditing ? <X size={14} /> : <Pencil size={14} />}
            {factsEditing ? "完成编辑" : "编辑最终稿"}
          </button>
        </div>
      </div>
      {factsEditing ? (
        <p className="document-save-summary" role="status">
          {[decisionsEditor.saveState, actionsEditor.saveState, risksEditor.saveState].includes("error")
            ? "部分内容保存失败，本地草稿已保留"
            : [decisionsEditor.saveState, actionsEditor.saveState, risksEditor.saveState].includes("saving")
              ? "正在自动保存用户最终稿"
              : [decisionsEditor.saveState, actionsEditor.saveState, risksEditor.saveState].includes("unsaved")
                ? "等待自动保存"
                : "用户最终稿已保存"}
        </p>
      ) : null}
      {factsEditing && decisionsEditor.recoveredLocalDraft ? <p className="inline-warning">已恢复上次未保存的决策草稿。</p> : null}
      {factsEditing && actionsEditor.recoveredLocalDraft ? <p className="inline-warning">已恢复上次未保存的行动项草稿。</p> : null}
      {factsEditing && risksEditor.recoveredLocalDraft ? <p className="inline-warning">已恢复上次未保存的风险草稿。</p> : null}
    </>
  );
}

function DecisionList({ editors, navigation }: ActionsProps) {
  const { decisionsEditor, factsEditing } = editors;
  const { showEvidence } = navigation;
  if (!decisionsEditor.draft.length && !factsEditing) return null;
  return (
    <>
      <h3 className="action-group-title">决策记录</h3>
      <div className="action-list">
        {decisionsEditor.draft.map((decision, index) => (
          <article key={decision.id} className={`action-item${factsEditing ? " action-item--editing" : !["confirmed", "dismissed"].includes(decision.status) ? " fact-row--unknown" : ""}`}>
            {factsEditing ? (
              <>
                <textarea
                  value={decision.text}
                  onChange={(event) => decisionsEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, text: event.target.value } : item))}
                  aria-label={`编辑决策 ${index + 1}`}
                />
                <div className="fact-edit-meta">
                  <select
                    value={decision.status}
                    onChange={(event) => decisionsEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, status: event.target.value } : item))}
                    aria-label={`决策 ${index + 1} 状态`}
                  >
                    <option value="candidate">待确认</option>
                    <option value="confirmed">已确认</option>
                    <option value="dismissed">已放弃</option>
                  </select>
                  <button className="icon-button icon-button--small" type="button" onClick={() => decisionsEditor.setDraft((items) => items.filter((_, itemIndex) => itemIndex !== index))} aria-label={`删除决策 ${index + 1}`} title="删除"><Trash2 size={14} /></button>
                </div>
              </>
            ) : (
              <>
                <span className="fact-status-label" aria-label={`决策 ${index + 1} 状态：${decisionConfirmationLabel(decision.status)}`}>{decisionConfirmationLabel(decision.status)}</span>
                <p>{decision.text}</p>
                {decision.evidenceSegmentId ? <button type="button" onClick={() => showEvidence(decision.evidenceSegmentId!)}>查看依据</button> : null}
              </>
            )}
          </article>
        ))}
      </div>
      {factsEditing ? (
        <button className="secondary-button compact-button fact-add-button" type="button" onClick={() => decisionsEditor.setDraft((items) => [...items, { id: `decision-user-${Date.now()}`, text: "", status: "confirmed", evidenceSegmentId: null }])}>
          <Plus size={14} />添加决策
        </button>
      ) : null}
    </>
  );
}

function ActionList({ editors, navigation }: ActionsProps) {
  const { actionsEditor, factsEditing } = editors;
  const { showEvidence } = navigation;
  if (!actionsEditor.draft.length && !factsEditing) return null;
  return (
    <>
      <h3 className="action-group-title">行动项</h3>
      <div className="action-list">
        {actionsEditor.draft.map((action, index) => (
          <article key={action.id} className={`action-item${factsEditing ? " action-item--editing" : ""}`}>
            {factsEditing ? (
              <>
                <textarea value={action.text} onChange={(event) => actionsEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, text: event.target.value } : item))} aria-label={`编辑行动项 ${index + 1}`} />
                <div className="fact-edit-fields">
                  <input value={action.owner ?? ""} onChange={(event) => actionsEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, owner: event.target.value || null } : item))} placeholder="负责人" aria-label={`行动项 ${index + 1} 负责人`} />
                  <input value={action.deadline ?? ""} onChange={(event) => actionsEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, deadline: event.target.value || null } : item))} placeholder="截止时间" aria-label={`行动项 ${index + 1} 截止时间`} />
                  <button className="icon-button icon-button--small" type="button" onClick={() => actionsEditor.setDraft((items) => items.filter((_, itemIndex) => itemIndex !== index))} aria-label={`删除行动项 ${index + 1}`} title="删除"><Trash2 size={14} /></button>
                </div>
              </>
            ) : (
              <>
                <p>{action.text}</p>
                {action.owner || action.deadline ? <span>{[action.owner ? `负责人：${action.owner}` : null, action.deadline ? `截止：${action.deadline}` : null].filter(Boolean).join(" · ")}</span> : null}
                {action.evidenceSegmentId ? <button type="button" onClick={() => showEvidence(action.evidenceSegmentId!)}>查看依据</button> : null}
              </>
            )}
          </article>
        ))}
      </div>
      {factsEditing ? (
        <button className="secondary-button compact-button fact-add-button" type="button" onClick={() => actionsEditor.setDraft((items) => [...items, { id: `action-user-${Date.now()}`, text: "", status: "open", evidenceSegmentId: null, owner: null, deadline: null }])}>
          <Plus size={14} />添加行动项
        </button>
      ) : null}
    </>
  );
}

function RiskList({ editors, navigation }: ActionsProps) {
  const { risksEditor, factsEditing } = editors;
  const { showEvidence } = navigation;
  if (!risksEditor.draft.length && !factsEditing) return null;
  return (
    <>
      <h3 className="action-group-title">风险</h3>
      <div className="action-list">
        {risksEditor.draft.map((risk, index) => (
          <article key={risk.id} className={`action-item${factsEditing ? " action-item--editing" : ""}`}>
            {factsEditing ? (
              <>
                <textarea value={risk.text} onChange={(event) => risksEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, text: event.target.value } : item))} aria-label={`编辑风险 ${index + 1}`} />
                <div className="fact-edit-fields">
                  <input value={risk.mitigation ?? ""} onChange={(event) => risksEditor.setDraft((items) => items.map((item, itemIndex) => itemIndex === index ? { ...item, mitigation: event.target.value || null } : item))} placeholder="应对建议" aria-label={`风险 ${index + 1} 应对建议`} />
                  <button className="icon-button icon-button--small" type="button" onClick={() => risksEditor.setDraft((items) => items.filter((_, itemIndex) => itemIndex !== index))} aria-label={`删除风险 ${index + 1}`} title="删除"><Trash2 size={14} /></button>
                </div>
              </>
            ) : (
              <>
                <p>{risk.text}</p>
                {risk.mitigation ? <span>应对：{risk.mitigation}</span> : null}
                {risk.evidenceSegmentId ? <button type="button" onClick={() => showEvidence(risk.evidenceSegmentId!)}>查看依据</button> : null}
              </>
            )}
          </article>
        ))}
      </div>
      {factsEditing ? (
        <button className="secondary-button compact-button fact-add-button" type="button" onClick={() => risksEditor.setDraft((items) => [...items, { id: `risk-user-${Date.now()}`, text: "", status: "open", evidenceSegmentId: null, mitigation: null }])}>
          <Plus size={14} />添加风险
        </button>
      ) : null}
    </>
  );
}

export function ReviewActionsTab(model: ActionsProps) {
  const { state } = model.props;
  const { decisionsEditor, actionsEditor, risksEditor, factsEditing } = model.editors;
  const { actionUnavailable, hasDecisionContent, riskUnavailable, hasRiskContent } = availability(model);
  const { showDocumentRevisions } = model.history;
  return (
    <div className="actions-layout">
      <section>
        <FactsHeading {...model} />
        <DecisionList {...model} />
        <ActionList {...model} />
        <KeptSuggestions {...model} />
        {actionUnavailable ? <p className={actionUnavailable.className}>{actionUnavailable.text}</p> : null}
        {!factsEditing && !hasDecisionContent && state.minutes ? (
          <p className="review-empty">本次会议尚未形成明确决策或行动项。</p>
        ) : null}
        {decisionsEditor.error ? <p className="inline-error">决策保存失败：{decisionsEditor.error}<button type="button" onClick={() => void decisionsEditor.saveNow()}>重试</button></p> : null}
        {actionsEditor.error ? <p className="inline-error">行动项保存失败：{actionsEditor.error}<button type="button" onClick={() => void actionsEditor.saveNow()}>重试</button></p> : null}
        <DocumentHistory history={model.history} kind="decisions" />
        <DocumentHistory history={model.history} kind="action_items" />
      </section>
      <section>
        <div className="facts-heading">
          <div><span className="section-kicker">继续确认</span><h2>风险与未闭环</h2></div>
          <button className="icon-button icon-button--small" type="button" onClick={() => void showDocumentRevisions("risks")} aria-label="查看风险版本历史" title="风险版本历史">
            <History size={15} />
          </button>
        </div>
        <RiskList {...model} />
        <OpenQuestions {...model} />
        {riskUnavailable ? <p className={riskUnavailable.className}>{riskUnavailable.text}</p> : null}
        {!factsEditing && !hasRiskContent && state.minutes ? (
          <p className="review-empty">没有未闭环风险或待确认问题。</p>
        ) : null}
        {risksEditor.error ? <p className="inline-error">风险保存失败：{risksEditor.error}<button type="button" onClick={() => void risksEditor.saveNow()}>重试</button></p> : null}
        <DocumentHistory history={model.history} kind="risks" />
      </section>
    </div>
  );
}

function KeptSuggestions({ editors, navigation }: ActionsProps) {
  const { keptSuggestions } = editors;
  const { showEvidence } = navigation;
  if (!keptSuggestions.length) return null;
  return (
    <>
      <h3 className="action-group-title">保留的会中建议</h3>
      <div className="action-list">
        {keptSuggestions.map((suggestion) => (
          <article key={suggestion.suggestionId} className="action-item">
            <p>{suggestion.text ?? suggestion.draftText}</p>
            <button type="button" onClick={() => showEvidence(suggestion.evidenceSegmentId)}>
              查看依据
            </button>
          </article>
        ))}
      </div>
    </>
  );
}

function OpenQuestions({ editors, navigation }: ActionsProps) {
  const { reviewQuestions } = editors;
  const { showEvidence } = navigation;
  if (!reviewQuestions.length) return null;
  return (
    <>
      <h3 className="action-group-title">待确认问题</h3>
      <div className="action-list">
        {reviewQuestions.map((question) => (
          <article key={normalizedTextKey(question.text)} className="action-item">
            <p>{question.text}</p>
            {question.evidenceSegmentId ? (
              <button type="button" onClick={() => showEvidence(question.evidenceSegmentId!)}>
                查看上下文
              </button>
            ) : null}
          </article>
        ))}
      </div>
    </>
  );
}
