import { useCallback, useEffect, useLayoutEffect, useRef, useState, type ClipboardEvent } from "react";
import { DefaultChatTransport, type UIMessage } from "ai";
import { useChat } from "@ai-sdk/react";
import { marked } from "marked";
import { Button } from "./components/ui/button";
import { Message, MessageContent } from "./components/ai-elements/message";
import { AppShell } from "./registry/AppShell/AppShell";
import { ChatHeader } from "./registry/ChatHeader/ChatHeader";
import { Composer } from "./registry/Composer/Composer";
import { ConversationNavigation } from "./registry/ConversationNavigation/ConversationNavigation";
import { MessageBody } from "./registry/MessageBody/MessageBody";
import { BrowserCaptureProvider, useBrowserSessionId, useCapture, type CaptureRegistry } from "./registry/capture";
import { copyShare, isMeaningfulDraft, lengthBucket } from "./registry/action-measurements";

type ConversationSummary = { id: string; title: string };
type StoredMessage = { id: string; role: "user" | "assistant"; content: string };
type Conversation = ConversationSummary & { temporary?: boolean; messages: StoredMessage[] };
type Quota = { state: "ok" | "near_limit" | "limited" | "unknown"; windows: { label: string; used_percent: number }[]; resets_at: string | null };

function quotaLabel(quota: Quota) {
  if (quota.state === "unknown") return "Unknown";
  const windows = quota.windows.map(({ label, used_percent }) => `${label}: ${Math.round(100 - used_percent)}% remaining`).join(" · ");
  if (quota.state === "limited") return `Limit reached${quota.resets_at ? ` · resets ${new Date(quota.resets_at).toLocaleString()}` : ""}${windows ? ` · ${windows}` : ""}`;
  if (!windows) return quota.state === "near_limit" ? "Near limit" : "Available";
  return quota.state === "near_limit" ? `Near limit · ${windows}` : windows;
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const response = await fetch(path, init);
  if (!response.ok) throw new Error(`Chat request failed (${response.status})`);
  return response.json() as Promise<T>;
}

function toUIMessage(message: StoredMessage): UIMessage {
  return { id: message.id, role: message.role, parts: [{ type: "text", text: message.content }] };
}

function messageText(message: UIMessage) {
  return message.parts.filter((part) => part.type === "text").map((part) => part.text).join("\n\n");
}

function copyLengths(source: Element, selection: Range) {
  const walker = document.createTreeWalker(source, NodeFilter.SHOW_TEXT);
  let copied = 0;
  let total = 0;
  for (let node = walker.nextNode() as Text | null; node; node = walker.nextNode() as Text | null) {
    // Skip text no selection can cover: controls, generated captions, and markup whitespace outside code.
    if (node.parentElement?.closest('button, caption, [data-slot="code-block-header"]')) continue;
    if (!node.data.trim() && !node.parentElement?.closest("pre")) continue;
    total += node.length;
    if (!selection.intersectsNode(node)) continue;
    const from = selection.startContainer === node ? selection.startOffset : 0;
    const to = selection.endContainer === node ? selection.endOffset : node.length;
    copied += to - from;
  }
  return { copied, total };
}

function ConversationEvents({ id }: { id?: string }) {
  const { emit } = useCapture<"conversation_started" | "conversation_ended">();
  const emitRef = useRef(emit);
  emitRef.current = emit;
  useEffect(() => {
    if (!id) return;
    const send = emitRef.current;
    let open = true;
    const leave = () => {
      if (!open) return;
      open = false;
      send("conversation_ended", {});
    };
    const resume = (event: PageTransitionEvent) => {
      if (!event.persisted || open) return;
      open = true;
      send("conversation_started", {});
    };
    send("conversation_started", {});
    window.addEventListener("pagehide", leave);
    window.addEventListener("pageshow", resume);
    return () => {
      window.removeEventListener("pagehide", leave);
      window.removeEventListener("pageshow", resume);
      leave();
    };
  }, [id]);
  return null;
}

function ConversationChat({ conversation, temporary, onTemporaryChat, onQuotaRefresh }: { conversation: Conversation; temporary: boolean; onTemporaryChat: () => void; onQuotaRefresh: () => Promise<Quota | undefined> }) {
  const storedMessageCount = useRef(conversation.messages.length).current;
  const listRef = useRef<HTMLDivElement>(null);
  const followLatest = useRef(true);
  const previousStatus = useRef("ready");
  const draftLength = useRef(0);
  const answerBeganAt = useRef<number | undefined>(undefined);
  const getSessionId = useBrowserSessionId();
  const { emit } = useCapture<"message_sent" | "answer_shown" | "answer_copied" | "code_copied" | "generation_stopped" | "draft_deleted">();
  const emitRef = useRef(emit);
  emitRef.current = emit;
  const [finishedAnswer, setFinishedAnswer] = useState<UIMessage>();
  const [sendError, setSendError] = useState<string>();
  const { messages, sendMessage, status, stop, error } = useChat({
    id: conversation.id,
    messages: conversation.messages.map(toUIMessage),
    transport: new DefaultChatTransport({ api: "/api/chat" }),
    onFinish: ({ message, isAbort, isDisconnect, isError }) => {
      // A stopped answer stays on screen but never finishes, so it is not an answer shown.
      if (!isAbort && !isDisconnect && !isError) setFinishedAnswer(message);
    },
  });
  const contentKey = messages.map(messageText).join("\n\n");
  useEffect(() => {
    if (!finishedAnswer || status !== "ready") return;
    setFinishedAnswer(undefined);
    const content = messageText(finishedAnswer);
    if (!content.trim()) return;
    let hasCode = false;
    let hasTable = false;
    marked.walkTokens(marked.lexer(content), (token) => {
      if (token.type === "code") hasCode = true;
      if (token.type === "table") hasTable = true;
    });
    emitRef.current("answer_shown", {
      length_bucket: lengthBucket(content.length, "answer"),
      has_code: hasCode,
      has_table: hasTable,
      has_reasoning: finishedAnswer.parts.some((part) => part.type === "reasoning"),
    });
  }, [finishedAnswer, status]);
  useLayoutEffect(() => {
    if (followLatest.current && listRef.current) listRef.current.scrollTop = listRef.current.scrollHeight;
    if (status === "streaming" && answerBeganAt.current === undefined) answerBeganAt.current = performance.now();
  }, [contentKey, status]);
  useEffect(() => {
    if ((previousStatus.current === "streaming" || previousStatus.current === "submitted") && status === "ready") onQuotaRefresh();
    previousStatus.current = status;
  }, [status, onQuotaRefresh]);
  useEffect(() => {
    if (!error) return;
    let current = true;
    void onQuotaRefresh().then((value) => {
      if (!current) return;
      if (!value) {
        setSendError(error.message || "The answer could not be loaded. Try again.");
        return;
      }
      setSendError(value.state === "limited"
        ? `The usage limit is reached${value.resets_at ? ` and resets ${new Date(value.resets_at).toLocaleString()}` : ""}.`
        : error.message || "The answer could not be loaded. Try again.");
    });
    return () => { current = false; };
  }, [error, onQuotaRefresh]);

  function captureCopy(event: ClipboardEvent<HTMLElement>) {
    const selection = window.getSelection();
    if (!selection || selection.isCollapsed || !selection.rangeCount) return;
    const range = selection.getRangeAt(0);
    const message = event.currentTarget;
    if (!message.contains(range.startContainer) || !message.contains(range.endContainer)) return;
    const answer = message.querySelector('[data-slot="answer-content"]');
    if (!answer || !range.intersectsNode(answer)) return;
    const code = [...answer.querySelectorAll('[data-slot="code-block-content"]')]
      .find((node) => node.contains(range.startContainer) && node.contains(range.endContainer));
    const { copied, total } = copyLengths(code ?? answer, range);
    if (copied) emit(code ? "code_copied" : "answer_copied", { share_bucket: copyShare(copied, total) });
  }

  return <div data-chat-shell className="flex h-full min-h-0 min-w-0 flex-col">
    <ChatHeader title={temporary ? "Temporary chat" : conversation.title} onOpenSettings={() => {}} />
    <div ref={listRef} onScroll={(event) => { const target = event.currentTarget; followLatest.current = target.scrollHeight - target.scrollTop - target.clientHeight < 80; }} className="min-h-0 flex-1 overflow-y-auto p-space-4">
      {temporary
        ? <p role="note" className="mx-auto mb-space-3 w-full max-w-content text-sm">It isn't listed in your chats and sends no behaviour data.</p>
        : <div className="mx-auto mb-space-3 flex w-full max-w-content justify-end"><Button type="button" size="sm" variant="outline" onClick={onTemporaryChat}>Temporary chat</Button></div>}
      <ol aria-label="Conversation messages" className="mx-auto flex w-full max-w-content flex-col gap-space-4">
        {messages.map((message, index) => {
          const content = messageText(message);
          return <li key={message.id} onCopy={message.role === "assistant" ? captureCopy : undefined}>
            {message.role === "assistant" ? <MessageBody content={content || " "} streaming={index === messages.length - 1 && (status === "submitted" || status === "streaming")} initiallyOpen={index >= storedMessageCount} /> : <Message role="user" from="user"><MessageContent>{content}</MessageContent></Message>}
          </li>;
        })}
      </ol>
      {(sendError || error) && <p role="alert" className="mx-auto mt-space-3 max-w-content text-destructive">{sendError || "The answer could not be loaded. Try again."}</p>}
    </div>
    <div className="mx-auto flex w-full max-w-content min-w-0 items-end gap-space-2 p-space-4">
      <Composer attachments={[]} shortcuts={[]} disabled={status === "submitted" || status === "streaming"} attachmentsEnabled={false} onAttachmentRejected={() => setSendError("Attachments are not supported in chat. Your draft is unchanged.")} onDraftChange={(text) => {
        if (!text && draftLength.current) {
          emit("draft_deleted", { length_bucket: lengthBucket(draftLength.current, "message_and_draft") });
        }
        draftLength.current = isMeaningfulDraft(text.trim().length) ? text.length : 0;
      }} onSubmit={async (message) => {
        if (message.files.length) {
          setSendError("Attachments are not supported in chat. Your draft is unchanged.");
          throw new Error("Attachments are not supported in chat.");
        }
        setSendError(undefined);
        if (message.text.trim() && status !== "submitted" && status !== "streaming") {
          const sessionId = getSessionId();
          draftLength.current = 0;
          answerBeganAt.current = undefined;
          emit("message_sent", { length_bucket: lengthBucket(message.text.length, "message_and_draft"), attachment_count: message.files.length });
          void sendMessage({ text: message.text }, { body: { session_id: sessionId } });
        }
      }} />
      {(status === "submitted" || status === "streaming") && <Button type="button" variant="outline" onClick={() => {
        const seconds = answerBeganAt.current === undefined ? 0 : (performance.now() - answerBeganAt.current) / 1000;
        emit("generation_stopped", { seconds_since_answer: seconds });
        void stop();
      }}>Stop</Button>}
    </div>
  </div>;
}

export function ChatApp({ captureRegistry }: { captureRegistry?: CaptureRegistry }) {
  const [conversations, setConversations] = useState<ConversationSummary[]>([]);
  const [conversation, setConversation] = useState<Conversation>();
  const [conversationRevision, setConversationRevision] = useState(0);
  const [temporary, setTemporary] = useState(false);
  const [quota, setQuota] = useState("Unknown");
  const [error, setError] = useState(false);
  // A temporary chat exists only while it is open: leaving it deletes it. If the request is lost,
  // the server's daily cleanup removes what is left.
  const open = useRef<string | undefined>(undefined);
  const leaveTemporary = useCallback((next?: Conversation | ConversationSummary & { temporary?: boolean }) => {
    const left = open.current;
    open.current = next?.temporary ? next.id : undefined;
    if (left && left !== open.current) void fetch(`/api/conversations/${left}`, { method: "DELETE", keepalive: true }).catch(() => {});
  }, []);
  useEffect(() => {
    const onPageHide = () => leaveTemporary();
    window.addEventListener("pagehide", onPageHide);
    return () => { window.removeEventListener("pagehide", onPageHide); leaveTemporary(); };
  }, [leaveTemporary]);
  const refreshQuota = useCallback(async () => {
    try {
      const value = await request<Quota>("/api/quota");
      setQuota(quotaLabel(value));
      return value;
    } catch {
      setQuota("Unknown");
      return undefined;
    }
  }, []);

  const openConversation = useCallback(async (id: string) => {
    try {
      const opened = await request<Conversation>(`/api/conversations/${id}`);
      leaveTemporary(opened);
      setConversation(opened);
      // The server decides, so a temporary chat can never come back as an ordinary one.
      setTemporary(opened.temporary === true);
      setConversationRevision((revision) => revision + 1);
      setError(false);
    } catch {
      setError(true);
    }
  }, [leaveTemporary]);

  const newChat = useCallback(async (isTemporary = false) => {
    try {
      const created = await request<ConversationSummary>("/api/conversations", isTemporary
        ? { method: "POST", headers: { "content-type": "application/json" }, body: JSON.stringify({ temporary: true }) }
        : { method: "POST" });
      leaveTemporary(isTemporary ? { ...created, temporary: true } : created);
      // A temporary chat stays out of the list of chats.
      if (!isTemporary) setConversations((current) => [created, ...current.filter(({ id }) => id !== created.id)]);
      setTemporary(isTemporary);
      setConversation({ ...created, messages: [] });
      setConversationRevision((revision) => revision + 1);
      setError(false);
    } catch {
      setError(true);
    }
  }, [leaveTemporary]);

  useEffect(() => {
    let current = true;
    void request<ConversationSummary[]>("/api/conversations").then(async (items) => {
      if (!current) return;
      setConversations(items);
      if (items[0]) await openConversation(items[0].id);
    }).catch(() => { if (current) setError(true); });
    void request<Quota>("/api/quota").then((value) => {
      if (current) setQuota(quotaLabel(value));
    }).catch(() => { if (current) setQuota("Unknown"); });
    return () => { current = false; };
  }, [openConversation]);

  const content = <AppShell panelOpen={false} slots={{
    navigation: [<ConversationNavigation key="navigation" items={conversations.map(({ id, title }) => ({ id, label: title }))} recent={[]} projects={[]} quota={quota} onNewChat={() => void newChat()} onSelect={(id) => void openConversation(id)} />],
    main: [conversation
      ? <ConversationChat key={`${conversation.id}-${conversationRevision}`} conversation={conversation} temporary={temporary} onTemporaryChat={() => void newChat(true)} onQuotaRefresh={refreshQuota} />
      : <main key="empty" className="flex h-full min-h-0 flex-col items-center justify-center gap-space-3 overflow-y-auto p-space-4"><h1 className="text-heading-2 font-semibold">Implicity</h1><p>Start a conversation.</p><Button onClick={() => void newChat()}>New chat</Button><Button variant="outline" onClick={() => void newChat(true)}>Temporary chat</Button>{error && <p role="alert">The chat service could not be reached.</p>}</main>],
  }} />;
  return captureRegistry ? <BrowserCaptureProvider registry={captureRegistry} conversationId={conversation?.id} temporary={temporary} sessionRequired>
    <ConversationEvents id={conversation?.id} />
    {content}
  </BrowserCaptureProvider> : content;
}
