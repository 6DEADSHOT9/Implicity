import { useCallback, useEffect, useId, useState, type ReactNode } from "react";
import { Button } from "./components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "./components/ui/card";
import { Label } from "./components/ui/label";
import { Switch } from "./components/ui/switch";

export type Consent = { memory: boolean; deleted_drafts: boolean; state_inference: boolean };
const switches: { id: keyof Consent; label: string; line: string }[] = [
  { id: "memory", label: "Memory", line: "Remember what matters from your chats, so answers fit you." },
  { id: "deleted_drafts", label: "Deleted drafts", line: "Read the messages you start and then delete, to understand what you were reaching for. Their text is sent to the remote model with that turn." },
  { id: "state_inference", label: "State inference", line: "Notice from how you type and read when you are rushed or tired, and adapt to it." },
];

/** All three are on by default (ADR 0015). The server keeps the one answer, so every browser reads it from there. */
type Answer = "unanswered" | Consent;

async function loadConsent(): Promise<Answer> {
  const response = await fetch("/consent");
  if (response.status === 404) return "unanswered";
  if (!response.ok) throw new Error("consent could not be read");
  return await response.json() as Consent;
}

/** Whether the choices were kept. Onboarding is not complete until the server has them. */
async function saveConsent(consent: Consent) {
  try {
    return (await fetch("/consent", { method: "PUT", headers: { "content-type": "application/json" }, body: JSON.stringify(consent) })).ok;
  } catch {
    return false;
  }
}

export function Onboarding({ onDone }: { onDone: (consent: Consent) => void }) {
  const [step, setStep] = useState<"intro" | "consent">("intro");
  const [consent, setConsent] = useState<Consent>({ memory: true, deleted_drafts: true, state_inference: true });
  const [failed, setFailed] = useState(false);
  const [saving, setSaving] = useState(false);
  const prefix = useId();
  const start = async () => {
    setSaving(true);
    if (await saveConsent(consent)) onDone(consent);
    else { setFailed(true); setSaving(false); }
  };
  return <main className="flex h-full min-h-0 items-center justify-center overflow-y-auto p-space-4">
    {step === "intro"
      ? <Card className="w-full max-w-content">
        <CardHeader><CardTitle><h1 className="text-heading-2 font-semibold">Welcome to Implicity</h1></CardTitle><CardDescription>A chat that adapts to you. It learns from what you do as well as what you say, and what it learns is stored on this machine.</CardDescription></CardHeader>
        <CardFooter><Button type="button" onClick={() => setStep("consent")}>Continue</Button></CardFooter>
      </Card>
      : <Card className="w-full max-w-content">
        <CardHeader><CardTitle><h1 className="text-heading-2 font-semibold">What Implicity may use</h1></CardTitle><CardDescription>You can change any of these later, in Settings.</CardDescription></CardHeader>
        <CardContent className="flex flex-col gap-space-3">
          {switches.map(({ id, label, line }) => <div key={id} className="flex items-start justify-between gap-space-3">
            <div className="min-w-0"><Label htmlFor={`${prefix}-${id}`} className="font-semibold">{label}</Label><p id={`${prefix}-${id}-line`} className="break-words text-sm">{line}</p></div>
            <Switch id={`${prefix}-${id}`} aria-describedby={`${prefix}-${id}-line`} checked={consent[id]} onCheckedChange={(checked) => setConsent((current) => ({ ...current, [id]: checked }))} />
          </div>)}
          <p className="break-words text-sm">A typing profile is kept: how you type, never what you type.</p>
        </CardContent>
        <CardFooter><div className="flex min-w-0 flex-col gap-space-2">{failed && <p role="alert" className="break-words text-sm text-destructive">Your choices could not be saved. Try again.</p>}<Button type="button" disabled={saving} onClick={() => void start()}>Start</Button></div></CardFooter>
      </Card>}
  </main>;
}

/** The intro and consent screen until the server has the person's answer; then the app. */
export function FirstRun({ children }: { children: ReactNode }) {
  const [answer, setAnswer] = useState<Answer | "loading" | "failed">("loading");
  const load = useCallback(() => {
    setAnswer("loading");
    loadConsent().then(setAnswer, () => setAnswer("failed"));
  }, []);
  useEffect(load, [load]);
  if (answer === "loading") return null;
  if (answer === "failed") return <main className="flex h-full min-h-0 flex-col items-center justify-center gap-space-3 p-space-4"><p role="alert">Your choices could not be loaded.</p><Button type="button" onClick={load}>Try again</Button></main>;
  return answer === "unanswered" ? <Onboarding onDone={setAnswer} /> : children;
}
