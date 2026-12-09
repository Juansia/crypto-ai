export default function TokenUsage({ usage }) {
  if (!usage) return null;
  return <p className="font-sans text-sm text-ink-2">
    {usage.status === "none"
      ? "The provider did not report token counts."
      : <>Original generation · {usage.input_tokens?.toLocaleString() ?? "unreported"} input
        {" · "}{usage.output_tokens?.toLocaleString() ?? "unreported"} output tokens
        {" · "}{usage.attempts} requests{usage.status === "partial" && " · partial provider counts"}</>}
  </p>;
}
