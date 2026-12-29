interface Row {
  correctionStatus?: string;
  revised: boolean;
  recoveryRaw?: boolean;
  segmentIds: string[];
}

export function CorrectionMark({ row, failures }: { row: Row; failures?: Set<string> }) {
  const status = row.correctionStatus;
  if (row.recoveryRaw) return <span className="correction-mark correction-mark--notice">补识别原文，未做AI校对</span>;
  if (status === "failed_preserved_original" && row.segmentIds.some(id => failures?.has(id))) {
    return <span className="correction-mark correction-mark--notice" title="校对未完成，录音和识别文字仍可用">
      校对未完成
    </span>;
  }
  if (status !== "changed" && status !== "no_change" && !(row.revised && !status)) return null;
  return <span className="correction-mark correction-mark--reviewed"
    title={status === "no_change" ? "校对未改字" : "可在复盘中查看原文与校对结果"}>已校对</span>;
}
