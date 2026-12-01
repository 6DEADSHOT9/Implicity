# A failed rendered component falls back to plain text

When Hermes renders a component and the spec is invalid or the component throws, that component is replaced by plain text and the rest of the answer is unaffected. The failure is logged locally and is never shown to the person as an error. This is recorded as the rule for now; better ways to recover, such as asking Hermes to repair the spec, may replace it later.
