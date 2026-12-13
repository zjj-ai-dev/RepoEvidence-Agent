import { useEffect, useState } from "react";
import type { EvidenceValidation, InvestigationReport, InvestigationRun, SourceResponse } from "./api/client";
import { api } from "./api/client";
import { reportFilename } from "./reportDownloads";
import { Icon } from "./Icon";
import { failureMessage, repoName, shortCommit, formatDuration } from "./format";
import { StatusBadge } from "./StatusBadge";

function CopyButton({ text, label }: { text: string; label: string }) {
  const [copied, setCopied] = useState(false);
  return <button className="text-action" type="button" onClick={async () => {
    try { await navigator.clipboard.writeText(text); setCopied(true); window.setTimeout(() => setCopied(false), 1800); }
    catch { setCopied(false); }
  }}><Icon name="copy" size={15} />{copied ? "已复制" : label}</button>;
}

function highlightLine(line: string, python: boolean) {
  if (!python) return line;
  const chunks = line.split(/(#[^\n]*|"[^"\n]*"|'[^'\n]*'|\b(?:def|class|return|if|elif|else|for|in|not|and|or|raise|try|except|with|import|from|self|None|True|False)\b)/g);
  return chunks.map((part, index) => {
    const kind = part.startsWith("#") ? "comment" : /^['"]/.test(part) ? "string" : /^(def|class|return|if|elif|else|for|in|not|and|or|raise|try|except|with|import|from|self|None|True|False)$/.test(part) ? "keyword" : "plain";
    return <span className={`syntax-${kind}`} key={index}>{part}</span>;
  });
}

function SourceCodeViewer({ source, evidence }: { source: SourceResponse; evidence: EvidenceValidation }) {
  const lines = source.source.split("\n");
  return <div className="source-view">
    <div className="source-toolbar"><div><Icon name="code" size={16} /><strong title={source.path}>{source.path}</strong><span>L{source.start_line}–{source.end_line}</span></div><CopyButton text={source.source} label="复制代码" /></div>
    <div className="code-scroll" role="region" aria-label="源码片段" tabIndex={0}>{lines.map((line, index) => {
      const lineNumber = source.start_line + index;
      const cited = lineNumber >= evidence.citation.start_line && lineNumber <= evidence.citation.end_line;
      return <div className={`code-line ${cited ? "code-line--cited" : ""}`} key={lineNumber}><span className="line-number">{lineNumber}</span><code>{highlightLine(line, source.path.endsWith(".py"))}</code></div>;
    })}</div>
    <p className="source-note"><Icon name="shield" size={14} />来自此任务固定 Snapshot；绿色行对应已通过校验的引用。</p>
  </div>;
}

function TextList({ items, empty }: { items: string[]; empty: string }) {
  return items.length ? <ul className="report-list">{items.map((item, index) => <li key={`${index}-${item.slice(0, 16)}`}>{item}</li>)}</ul> : <p className="muted-note">{empty}</p>;
}

function RetrievalDetails({ report }: { report: InvestigationReport }) {
  const info = report.retrieval_info;
  const value = (item: unknown) => item == null ? "未记录" : typeof item === "boolean" ? (item ? "是" : "否") : String(item);
  const mode = (item: string | null | undefined) => item === "bm25" ? "BM25 关键词" : item === "dense" ? "Dense 语义" : item === "hybrid" ? "Hybrid 混合" : value(item);
  const cache = (item: string | null | undefined) => item === "snapshot_cache_hit" ? "命中" : item === "snapshot_cache_miss" ? "未命中，新建" : item === "snapshot_rebuilt" ? "损坏后重建" : value(item);
  const index = (item: string | null | undefined) => item === "loaded" ? "已加载" : item === "built" ? "已构建" : item === "unavailable" ? "不可用" : item === "not_requested" ? "未请求" : value(item);
  return <section className="report-section retrieval-section">
    <details>
      <summary><Icon name="layers" size={17} />检索运行信息</summary>
      {info ? <dl className="retrieval-grid">
        <div><dt>检索模式</dt><dd>{mode(info.requested_mode)} → {mode(info.effective_mode)} · {value(info.retrieval_execution_status)} ({value(info.retrieval_success_count)}/{value(info.retrieval_query_count)} 次成功/尝试)</dd></div>
        <div><dt>初始召回</dt><dd>{value(info.initial_retrieval_status)} · {value(info.initial_retrieval_candidate_count)} 个候选 · {value(info.initial_retrieval_elapsed_ms)} ms</dd></div>
        <div><dt>Snapshot 缓存</dt><dd>{cache(info.snapshot_cache_status)}</dd></div>
        <div><dt>代码块缓存</dt><dd>{value(info.chunk_cache_hit)}</dd></div>
        <div><dt>BM25 索引</dt><dd>{index(info.bm25_index_status)}</dd></div>
        <div><dt>Dense 索引</dt><dd>{index(info.dense_index_status)}</dd></div>
        <div><dt>Embedding 模型</dt><dd>{value(info.embedding_model_status)} · {value(info.embedding_model_load_ms)} ms</dd></div>
        <div><dt>Dense 截断</dt><dd>代码块 {value(info.dense_truncated_chunk_count)} · 查询 {value(info.dense_query_truncated_count)}</dd></div>
        <div><dt>Rerank</dt><dd>请求 {value(info.rerank_requested)} · 应用 {value(info.rerank_applied)} · {value(info.rerank_elapsed_ms)} ms</dd></div>
        <div><dt>Embedding 版本</dt><dd title={info.embedding_revision ?? undefined}>{value(info.embedding_model_id)} · {value(info.embedding_revision)}</dd></div>
        <div><dt>Reranker 版本</dt><dd title={info.reranker_revision ?? undefined}>{value(info.reranker_model_id)} · {value(info.reranker_revision)}</dd></div>
        {!!info.warnings?.length && <div className="retrieval-warning"><dt>降级或告警</dt><dd><TextList items={info.warnings} empty="无" /></dd></div>}
      </dl> : <p className="muted-note">旧报告未记录检索模式、索引或缓存状态。</p>}
    </details>
  </section>;
}

function citationsForFile(
  file: NonNullable<InvestigationReport["relevant_files"]>[number],
  verified: EvidenceValidation[],
): EvidenceValidation[] {
  const byPath = verified.filter((item) => item.citation.path === file.path);
  if (file.symbol) {
    return byPath.filter((item) => item.citation.symbol?.trim() === file.symbol?.trim());
  }
  // Legacy report entries without a symbol can only be linked when the path has
  // exactly one verified citation; otherwise a path-only choice would be a guess.
  return byPath.length === 1 ? byPath : [];
}

export function ReportPanel({ run, attempt, report, isPreviousReport, source, activeEvidenceKey, sourceLoading, onEvidence }: {
  run: InvestigationRun | null;
  attempt: InvestigationRun | null;
  report: InvestigationReport | null;
  isPreviousReport: boolean;
  source: SourceResponse | null;
  activeEvidenceKey: string | null;
  sourceLoading: boolean;
  onEvidence: (item: EvidenceValidation) => void;
}) {
  const verified = report?.verified_evidence ?? [];
  const rejected = report?.rejected_evidence ?? [];
  const relevant = report?.relevant_files ?? [];
  const [linkCopied, setLinkCopied] = useState(false);
  const [summaryExpanded, setSummaryExpanded] = useState(false);
  const reportMissingTerminal = !!attempt && ["failed", "interrupted", "cancelled"].includes(attempt.state);
  const missingReportTitle = attempt?.state === "failed" ? "调查失败，报告未生成"
    : attempt?.state === "interrupted" ? "调查已中断，报告未生成"
      : attempt?.state === "cancelled" ? "调查已取消，报告未生成"
        : attempt ? "等待调查报告" : "暂无调查报告";
  const missingReportText = reportMissingTerminal
    ? failureMessage(attempt?.error, attempt?.end_reason)
    : attempt ? "报告生成后，这里将展示真实结论、校验结果与源码。"
      : "选择历史任务或开始调查，查看源码证据与报告。";
  useEffect(() => { setSummaryExpanded(false); }, [run?.run_id]);
  return <aside className="panel panel--report">
    <div className="panel-heading"><div><span className="eyebrow">03 / 证据报告</span><h2><Icon name="file" size={22} />调查结果</h2></div>{report && <div className="report-actions"><a className="outline-button" href={api.reportMarkdownUrl(report.run_id)} download={reportFilename(report, "md")}><Icon name="download" size={15} />下载 MD</a><a className="outline-button" href={api.reportJsonDownloadUrl(report.run_id)} download={reportFilename(report, "json")}><Icon name="download" size={15} />下载 JSON</a></div>}</div>
    {report ? <div className="report-scroll">
      {isPreviousReport && attempt && <div className={`previous-report-notice ${["failed", "cancelled", "interrupted"].includes(attempt.state) ? "is-failure" : ""}`} role="status"><Icon name={attempt.state === "succeeded" ? "clock" : "warning"} size={17} /><span>{attempt.state === "succeeded" ? "本次尝试已结束；当前报告来自此前成功的调查。" : attempt.state === "failed" ? `本次重新调查失败，以下保留上一次成功报告。${attempt.error ? ` 原因：${attempt.error}` : ""}` : attempt.state === "cancelled" ? "本次重新调查已取消，以下保留上一次成功报告。" : attempt.state === "interrupted" ? "本次重新调查中断，以下保留上一次成功报告。" : "正在执行新的调查尝试；下方仍是上一次成功报告。"}</span></div>}
      <div className={`report-status report-status--${report.status}`}><Icon name={report.status === "completed" ? "check" : "warning"} size={24} /><div><strong>{report.status === "completed" ? "调查报告已生成" : `调查结束：${report.status === "insufficient_evidence" ? "证据不足" : report.status === "step_limit" ? "达到调查限制" : report.status === "model_error" ? "模型调用失败" : report.status === "cancelled" ? "调查已取消" : "执行失败"}`}</strong><span>源码引用以独立校验结果为准，根因假设仍需验证。</span></div></div>
      <div className="report-context"><div><span>仓库</span><strong title={report.repository_url}>{repoName(report.repository_url)}</strong></div><div><span>固定 Commit</span><code title={report.resolved_commit_sha ?? report.requested_revision}>{shortCommit(report.resolved_commit_sha ?? report.requested_revision)}</code></div><div><span>运行耗时</span><strong>{report.metrics ? formatDuration(report.metrics.elapsed_seconds * 1000) : "—"}</strong></div></div>
      <h3 className="issue-heading" title={report.issue.title}>{report.issue.title}</h3>
      <section className="report-section"><h4><Icon name="list" size={18} />调查摘要</h4><p className={`report-prose ${!summaryExpanded && report.summary.length > 420 ? "report-prose--collapsed" : ""}`}>{report.summary || "报告没有提供摘要。"}</p>{report.summary.length > 420 && <button type="button" className="text-action summary-toggle" onClick={() => setSummaryExpanded((value) => !value)}>{summaryExpanded ? "收起摘要" : "展开完整摘要"}</button>}</section>
      <section className="report-section"><h4><Icon name="repo" size={18} />相关文件 <span className="count">{relevant.length}</span></h4>{relevant.length ? <div className="file-list">{relevant.map((file, index) => {
        const matches = citationsForFile(file, verified);
        const content = <><Icon name="code" size={16} /><span><code title={file.path}>{file.path}</code>{file.symbol && <small>{file.symbol}</small>}</span></>;
        if (matches.length === 1) {
          const match = matches[0];
          return <button className="file-row" key={`${file.path}-${index}`} type="button" onClick={() => onEvidence(match)} title="查看对应的已验证源码">{content}<em>L{match.citation.start_line}–{match.citation.end_line}</em></button>;
        }
        if (matches.length > 1) {
          return <div className="file-row file-row--multiple" key={`${file.path}-${index}`}>{content}<span className="file-row__ranges" aria-label="该符号的已验证引用">{matches.map((match, matchIndex) => <button type="button" key={`${match.citation.start_line}-${match.citation.end_line}-${matchIndex}`} onClick={() => onEvidence(match)}>L{match.citation.start_line}–{match.citation.end_line}</button>)}</span></div>;
        }
        return <div className="file-row" key={`${file.path}-${index}`}>{content}</div>;
      })}</div> : <p className="muted-note">报告没有列出相关文件。</p>}</section>
      <RetrievalDetails report={report} />
      <section className="report-section evidence-section"><h4><Icon name="shield" size={18} />已验证的证据 <span className="count count--green">{verified.length}</span></h4>{verified.length ? verified.map((item, index) => {
        const key = `${item.citation.path}:${item.citation.start_line}-${item.citation.end_line}`;
        const selected = activeEvidenceKey === key;
        return <article className={`evidence-card ${selected ? "evidence-card--selected" : ""}`} key={`${key}-${index}`}>
          <button type="button" onClick={() => onEvidence(item)} aria-expanded={selected} className="evidence-trigger"><span className="evidence-title"><Icon name="code" size={17} /><code title={item.citation.path}>{item.citation.path}</code><small>L{item.citation.start_line}–{item.citation.end_line}</small></span><span className="verified-badge"><Icon name="check" size={14} />已验证</span></button>
          {item.citation.symbol && <div className="evidence-symbol">{item.citation.symbol}</div>}
          <p>{item.citation.claim}</p>
          {selected && (sourceLoading ? <p className="muted-note">正在读取固定 Snapshot 的源码…</p> : source ? <SourceCodeViewer source={source} evidence={item} /> : <p className="muted-note">源码尚未加载。</p>)}
        </article>;
      }) : <p className="muted-note">没有通过校验的源码引用。</p>}</section>
      {rejected.length > 0 && <section className="report-section"><h4><Icon name="warning" size={18} />未通过校验的引用 <span className="count count--red">{rejected.length}</span></h4><div className="rejected-list">{rejected.map((item, index) => <div className="rejected-card" key={index}><strong>{item.citation.path}:{item.citation.start_line}–{item.citation.end_line}</strong><span>未验证，不能作为源码证据</span><TextList items={item.reasons ?? []} empty="校验器未给出原因。" /></div>)}</div></section>}
      <section className="report-section"><h4><Icon name="check" size={18} />有证据支持的发现</h4><TextList items={report.findings_supported_by_evidence ?? []} empty="尚无已验证发现。" /></section>
      <section className="report-section"><h4><Icon name="warning" size={18} />未验证根因假设</h4><TextList items={report.unverified_root_cause_hypotheses ?? []} empty="报告未提出根因假设。" /></section>
      <section className="report-section"><h4><Icon name="search" size={18} />待补充信息</h4><TextList items={report.missing_information ?? []} empty="没有列出待补充信息。" /></section>
      <section className="report-section"><h4><Icon name="list" size={18} />建议验证步骤</h4><TextList items={report.suggested_verification_steps ?? []} empty="报告未列出验证步骤。" /></section>
      {report.metrics && <div className="report-metrics"><span>{report.metrics.model_calls} 次模型请求</span><span>{report.metrics.tool_calls} 次工具调用</span><span>{verified.length} 条有效引用</span></div>}
      {run && <button className="text-action local-link" type="button" onClick={async () => { try { await navigator.clipboard.writeText(`${location.origin}/?run=${encodeURIComponent(report.run_id)}`); setLinkCopied(true); window.setTimeout(() => setLinkCopied(false), 1800); } catch { setLinkCopied(false); } }}><Icon name="link" size={15} />{linkCopied ? "已复制本地任务链接" : "复制本地任务链接"}</button>}
    </div> : <div className={`panel-empty ${reportMissingTerminal ? "panel-empty--failure" : ""}`}><Icon name={attempt?.state === "failed" || attempt?.state === "interrupted" ? "warning" : "file"} size={30} /><h3>{missingReportTitle}</h3><p>{missingReportText}</p></div>}
  </aside>;
}
