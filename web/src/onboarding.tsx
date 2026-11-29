import { useId, useState, type ReactNode } from "react";
import { Button } from "./components/ui/button";
import { Card, CardContent, CardDescription, CardFooter, CardHeader, CardTitle } from "./components/ui/card";
import { Label } from "./components/ui/label";
import { Switch } from "./components/ui/switch";

export const CONSENT_KEY = "implicity.consent";
export type Consent = { memory: boolean; deleted_drafts: boolean; state_inference: boolean };
const switches: { id: keyof Consent; label: string; line: string }[] = [
  { id: "memory", label: "Memory", line: "Remember what matters from your chats, so answers fit you." },
  { id: "deleted_drafts", label: "Deleted drafts", line: "Read the messages you start and then delete, to understand what you were reaching for. Their text is sent to the remote model with that turn." },
  { id: "state_inference", label: "State inference", line: "Notice from how you type and read when you are rushed or tired, and adapt to it." },
];

/** All three are on by default (ADR 0015). Storage can be unavailable, so nothing here may throw. */
export function loadConsent(): Consent | undefined {
  try {
    const value = JSON.parse(localStorage.getItem(CONSENT_KEY) ?? "null");
    return switches.every(({ id }) => typeof value?.[id] === "boolean") ? value : undefined;
  } catch {
    return undefined;
  }
}

/** Whether the choices were kept. Onboarding is not complete until they are. */
function saveConsent(consent: Consent) {
  try {
    localStorage.setItem(CONSENT_KEY, JSON.stringify(consent));
    return true;
  } catch {
    return false;
  }
}

export function Onboarding({ onDone }: { onDone: (consent: Consent) => void }) {
  const [step, setStep] = useState<"intro" | "consent">("intro");
  const [consent, setConsent] = useState<Consent>({ memory: true, deleted_drafts: true, state_inference: true });
  const [failed, setFailed] = useState(false);
  const prefix = useId();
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
        <CardFooter><div className="flex min-w-0 flex-col gap-space-2">{failed && <p role="alert" className="break-words text-sm text-destructive">Your choices could not be saved. Try again.</p>}<Button type="button" onClick={() => { if (saveConsent(consent)) onDone(consent); else setFailed(true); }}>Start</Button></div></CardFooter>
      </Card>}
  </main>;
}

/** The intro and consent screen on first run; the app once the person has agreed. */
export function FirstRun({ children }: { children: ReactNode }) {
  const [consent, setConsent] = useState(loadConsent);
  return consent ? children : <Onboarding onDone={setConsent} />;
}
