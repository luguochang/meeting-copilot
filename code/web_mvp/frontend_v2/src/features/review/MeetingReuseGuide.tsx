export function MeetingReuseGuide({ saved }: { saved: boolean }) {
  return <section className="meeting-reuse-guide" aria-label="会后内容复用步骤">
    <p>资料文本与项目事项分别确认。确认项目事项后才会更新 Wiki。</p>
    <ol>
      <li><strong>核对并保存人工终稿</strong><small>{saved ? "所选终稿已保存，可继续下方操作。" : "先完成文稿编辑并保存，不使用未保存草稿。"}</small></li>
      <li><strong>先存为草稿再确认</strong><small>使用下方入库按钮创建草稿，在资料库检查并确认后再引用。</small></li>
      <li><strong>按需提取项目变化</strong><small>明确点击 AI 提取才会发起核对。候选经你确认后才更新事项和 Wiki。</small></li>
      <li><strong>下次会议选择同项目与范围</strong><small>选择项目后即可查看上次会议、未完成待办和有效资料。</small></li>
    </ol>
  </section>;
}
