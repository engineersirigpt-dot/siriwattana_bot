"use client";

import { useEffect, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import {
  Bookmark,
  BookmarkCheck,
  Brain,
  ChevronDown,
  ChevronRight,
  Check,
  ClipboardList,
  Copy,
  Download,
  Eye,
  FileDown,
  FileText,
  Link2,
  Link2Off,
  Loader2,
  Lightbulb,
  Share2,
  Folder,
  FolderOpen,
  ImageIcon,
  LogOut,
  MessageSquare,
  Mic,
  Paperclip,
  Pencil,
  Plus,
  Search,
  Send,
  Sheet,
  Settings,
  Square,
  ThumbsDown,
  ThumbsUp,
  Trash2,
  Users,
  X,
} from "lucide-react";
import {
  API_BASE,
  api,
  friendlyError,
  getUiConfig,
  goSignIn,
  messageTooLong,
  newClientId,
  rememberRole,
  setDraftSource,
  signOut,
  CONNECTION_LOST_NOTE,
  StreamStartError,
  stopTurn,
  takeDraft,
  downloadSourceFile,
  exportAnswerDocx,
  exportAnswerPdf,
  exportAnswerXlsx,
  fetchAttachmentBlobUrl,
  forkSharedSession,
  getMemory,
  getRole,
  getSessionRecipients,
  getToken,
  getUsername,
  listShareableUsers,
  revokeSessionShare,
  sendChat,
  sendChatStream,
  sendFeedback,
  shareSession,
  transcribeAudio,
  type ShareUser,
} from "@/lib/api";
import { AlertModal, ConfirmModal, PromptModal } from "@/components/Modal";
import { MarkdownMessage } from "@/components/MarkdownMessage";
import { TranslationCard, translateJobs } from "@/components/chat/TranslationCard";
import ThemeToggle from "@/components/ThemeToggle";
import CapabilitiesModal from "@/components/CapabilitiesModal";
import MemoryModal from "@/components/MemoryModal";

export type Attachment = {
  id: number;
  filename: string;
  content_type: string;
  size_bytes: number;
  // Produced by the bot (Code Interpreter chart/workbook) → shown on the bot
  // bubble; false/absent = the user's own upload.
  generated?: boolean;
  // Local blob URL for an optimistic (not-yet-persisted) upload, so it previews
  // immediately without fetching from the server.
  previewUrl?: string;
};

export type Msg = {
  role: "user" | "bot";
  text: string;
  source?: string;
  attachments?: Attachment[];
  // For bot messages backed by a KB chunk: lets the UI surface the
  // "📎 ดาวน์โหลดเอกสารต้นฉบับ" button. Optional — LLM-only answers won't
  // have these fields and the button won't render.
  source_knowledge_id?: number | null;
  source_file?: string | null;
  // Carries the matching user question (the previous Msg) so the export
  // PDF can include it in the document header without re-deriving from
  // message order.
  question?: string;
  // chat_history row id of a bot answer + the viewer's 👍/👎 on it (if any).
  // id is absent for optimistic/streaming placeholders and blocked replies.
  id?: number;
  myVote?: "up" | "down" | null;
  // True while the backend is generating an image for this (streaming) bubble,
  // so we can show a "creating image" placeholder instead of the thinking dots.
  generatingImage?: boolean;
  // Agent V1 progress ("กำลังค้นข้อมูลจากเว็บ…") shown in place of "กำลังคิด…"
  // while the agent runs tools before its first answer token.
  agentStatus?: string;
  // True while this bot bubble is being streamed token-by-token. Drives the
  // "กำลังคิด…" indicator (when still empty) and the live cursor.
  streaming?: boolean;
};

export type Session = {
  id: number;
  title: string;
  created_at: string;
  updated_at: string;
  message_count: number;
  last_preview: string | null;
  is_saved: number;
};

export type TeamSession = {
  id: number;
  title: string;
  user_id: number;
  username: string;
  created_at: string;
  updated_at: string;
  message_count: number;
};

// A chat someone in the team explicitly shared. Visible to every signed-in
// user (not just admins). `shared_token` opens the read-only /chat/shared view.
export type SharedTeamSession = {
  id: number;
  title: string;
  user_id: number;
  username: string;
  shared_token: string;
  updated_at: string | null;
  message_count: number;
};

export type SearchHit = {
  id: number;
  session_id: number;
  session_title: string;
  question: string;
  answer: string;
  asked_at: string;
};

const OFFICE_MIMES = new Set([
  "application/pdf",
  "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
  "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
  "application/vnd.ms-excel", // legacy .xls
  "application/vnd.openxmlformats-officedocument.presentationml.presentation",
  "application/msword", // legacy .doc (the server converts it)
  "application/vnd.ms-powerpoint", // legacy .ppt
]);

// Office files accepted by extension too — browsers often send an empty/odd
// MIME for these (especially legacy .xls), so don't rely on MIME alone.
const OFFICE_EXTS = new Set([".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt"]);

const TEXT_EXTS = new Set([
  ".txt", ".md", ".markdown", ".csv", ".tsv", ".json", ".log",
  ".ini", ".env", ".cfg", ".conf", ".toml",
  ".py", ".js", ".mjs", ".ts", ".tsx", ".jsx",
  ".html", ".htm", ".css", ".scss", ".sass",
  ".sql", ".yaml", ".yml", ".xml",
  ".sh", ".bash", ".zsh", ".ps1", ".bat", ".cmd",
  ".java", ".c", ".h", ".cpp", ".hpp", ".cs", ".go", ".rs",
  ".rb", ".php", ".kt", ".swift", ".dart", ".lua", ".r", ".scala",
  ".vue", ".svelte", ".gradle", ".pl", ".pm",
]);

// Audio files are transcribed (Whisper) then summarised like any document.
const AUDIO_EXTS = new Set([".mp3", ".m4a", ".wav", ".webm", ".ogg", ".flac", ".mp4", ".mpga"]);

export const FILE_ACCEPT_ATTR = [
  "image/*",
  "audio/*",
  ".pdf", ".docx", ".doc", ".xlsx", ".xls", ".pptx", ".ppt",
  ...Array.from(AUDIO_EXTS),
  ...Array.from(TEXT_EXTS),
].join(",");

function fileExtension(name: string): string {
  const i = name.lastIndexOf(".");
  return i >= 0 ? name.slice(i).toLowerCase() : "";
}

// Why a file can't be attached, in plain Thai (matches the server's message).
export function unsupportedFileMessage(f: File): string {
  const ext = fileExtension(f.name);
  if (ext === ".heic" || ext === ".heif" || /heic|heif/i.test(f.type))
    return `รูป "${f.name}" เป็นแบบ HEIC ของ iPhone ซึ่งระบบยังอ่านไม่ได้ — แนบรูปจากแอปรูปภาพ (iPhone จะแปลงเป็น JPG ให้เอง) หรือแปลงเป็น JPG/PNG ก่อนแล้วแนบใหม่`;
  return `ไฟล์ "${f.name}" เป็นประเภทที่ระบบยังไม่รองรับ — รองรับ PDF, Word, Excel, PowerPoint, รูปภาพ (JPG/PNG/WebP/GIF), ไฟล์ข้อความหรือโค้ด และไฟล์เสียง`;
}

export function isAcceptedFile(f: File): boolean {
  if (/heic|heif/i.test(f.type) || /\.(heic|heif)$/i.test(f.name)) return false;
  if (f.type.startsWith("image/")) return true;
  if (f.type.startsWith("audio/")) return true;
  if (OFFICE_MIMES.has(f.type)) return true;
  const ext = fileExtension(f.name);
  return OFFICE_EXTS.has(ext) || TEXT_EXTS.has(ext) || AUDIO_EXTS.has(ext);
}

// "brain" used to be a third mode toggle for the central AI Brain. It's now
// queried automatically on every chat, so we don't expose it as a mode any
// more — only the user-facing modes (normal vs. คู่มือบริษัท) remain.
type ChatMode = "normal" | "company";

// Feature flag: the "คู่มือบริษัท" (company manual) mode is hidden for now —
// management wants to focus on general chat quality first and revisit company
// mode once the internal knowledge base is richer. Flip to `true` to bring the
// mode button + banner back; all the underlying code stays intact.
const COMPANY_MODE_ENABLED = false;

// Voice input (mic) is hidden for now. It requires HTTPS (a secure context) to
// access the microphone, and management is deciding whether to run the app over
// HTTPS (which brings a cert-trust step). Flip to `true` — together with an
// HTTPS deployment — to bring the mic button back; all the recording/transcribe
// code stays intact.
const MIC_ENABLED = false;

// "💡 ทำอะไรได้บ้าง" feature-discovery panel — parked for now (not felt needed
// yet). Flip to `true` to bring back the header button + empty-state link; the
// CapabilitiesModal and all wiring stay intact.
const HELP_PANEL_ENABLED = false;

// Which export format the user's request asked for (drives the download button
// under the matching answer). Mirrors the backend keyword set. Returns null
// when no format was requested — so nothing shows unless the user asked.
export function requestedExportFormat(
  question: string | undefined,
): "pdf" | "docx" | "xlsx" | null {
  if (!question) return null;
  const q = question.toLowerCase();
  if (/excel|xlsx|เอ็กเซล|สเปรดชี/.test(q)) return "xlsx";
  if (/word|docx|เวิร์ด|ไฟล์ doc/.test(q)) return "docx";
  if (/pdf|พีดีเอฟ/.test(q)) return "pdf";
  return null;
}

// True if the text contains a GitHub-flavoured Markdown table (a row of pipes
// followed by a |---|---| separator). Drives the "Export Excel" button.
export function hasMarkdownTable(text: string): boolean {
  const lines = text.split("\n");
  for (let i = 1; i < lines.length; i++) {
    if (!lines[i - 1].includes("|")) continue;
    const cells = lines[i]
      .split("|")
      .map((c) => c.trim())
      .filter(Boolean);
    if (cells.length > 0 && cells.every((c) => /^:?-{1,}:?$/.test(c))) return true;
  }
  return false;
}

// A spelling check on an attachment runs OCR + a slow, careful model pass
// (~1–2 min), so the wait indicator says so instead of a bare "thinking" that
// looks stuck. Keep in sync with _PROOFREAD_RE in backend/main.py.
export const PROOFREAD_RE =
  /คำผิด|พิมพ์ผิด|สะกดผิด|เขียนผิด|ตัวสะกด|การสะกด|ตรวจ(?:ทาน|อักษร|ภาษา|คำ)|พิสูจน์อักษร|ไวยากรณ์|proof\s*-?\s*read|typo|spell|grammar/i;

// Agent V1 tool-progress statuses streamed by /chat/stream (backend agent.py).
export const AGENT_STATUS_LABELS: Record<string, string> = {
  agent_searching: "กำลังค้นข้อมูลจากเว็บ…",
  agent_reading: "กำลังอ่านลิงก์…",
  agent_coding: "กำลังคำนวณ/วิเคราะห์ข้อมูลด้วย Python…",
  agent_document: "กำลังจัดทำเอกสารและตรวจไฟล์… (อาจใช้เวลา 1–2 นาที)",
  agent_writing: "กำลังเรียบเรียงคำตอบ…",
  mi_lookup: "กำลังดึงข้อมูลจากระบบ MI…",
};

function isProofreading(msg: Msg | undefined): boolean {
  return msg?.role === "user" && !!msg.attachments?.length && PROOFREAD_RE.test(msg.text);
}

const SPREADSHEET_RE = /\.(xlsx|xls|csv)$/i;

export function isImageSource(source: string | undefined): boolean {
  return source === "image_gen" || source === "image_edit";
}

// Spreadsheets and documents may go to the sandbox (Code Interpreter / Document
// Engine), which takes a while — say so instead of a bare "thinking".
export const DATA_FILE_RE = /\.(xlsx|xls|csv|docx|pptx|pdf)$/i;

function hasSpreadsheet(msg: Msg | undefined): boolean {
  return msg?.role === "user" && !!msg.attachments?.some((a) => DATA_FILE_RE.test(a.filename));
}

// Split a saved row's attachments: the user's uploads stay on their bubble;
// bot output (generated images, Code Interpreter files) goes on the answer.
export function splitAttachments(source: string | undefined, atts: Attachment[] | undefined) {
  const all = atts ?? [];
  if (source === "image_gen" || source === "image_edit") return { user: [], bot: all };
  return { user: all.filter((a) => !a.generated), bot: all.filter((a) => a.generated) };
}


function groupBySaved(sessions: Session[]) {
  const groups: Record<string, Session[]> = {
    บันทึกไว้: [],
    ล่าสุด: [],
  };
  for (const s of sessions) {
    if (s.is_saved) groups["บันทึกไว้"].push(s);
    else groups["ล่าสุด"].push(s);
  }
  return groups;
}

function groupByUser<T extends { username: string }>(sessions: T[]) {
  const groups: Record<string, T[]> = {};
  for (const s of sessions) {
    if (!groups[s.username]) groups[s.username] = [];
    groups[s.username].push(s);
  }
  return groups;
}

export default function ClassicChatPage() {
  const router = useRouter();
  const [sessions, setSessions] = useState<Session[]>([]);
  const [teamSessions, setTeamSessions] = useState<TeamSession[]>([]);
  const [sharedTeamSessions, setSharedTeamSessions] = useState<
    SharedTeamSession[]
  >([]);
  const [currentSid, setCurrentSid] = useState<number | null>(null);
  const [messages, setMessages] = useState<Msg[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [role, setRole] = useState<string | null>(null);
  const [memoryAvailable, setMemoryAvailable] = useState(false);
  const [showMemory, setShowMemory] = useState(false);
  const [username, setUsername] = useState<string | null>(null);
  const [search, setSearch] = useState("");
  const [searchResults, setSearchResults] = useState<SearchHit[] | null>(null);
  const [renameTarget, setRenameTarget] = useState<Session | null>(null);
  const [deleteTargetId, setDeleteTargetId] = useState<number | null>(null);
  const [adminDeleteTarget, setAdminDeleteTarget] = useState<{
    sid: number;
    owner: string;
    title: string;
  } | null>(null);
  const [alertMsg, setAlertMsg] = useState<string | null>(null);
  const [teamExpanded, setTeamExpanded] = useState(false);
  const [sharedTeamExpanded, setSharedTeamExpanded] = useState(false);
  // When viewing a teammate's shared chat read-only, this holds its share
  // token so the "รับเป็นแชทของฉัน" (fork) button knows what to clone.
  const [readOnlyToken, setReadOnlyToken] = useState<string | null>(null);
  const [forkingInline, setForkingInline] = useState(false);
  const [folderOpen, setFolderOpen] = useState<Record<string, boolean>>({
    บันทึกไว้: true,
    ล่าสุด: true,
  });
  const [readOnlyOwner, setReadOnlyOwner] = useState<string | null>(null);
  const [pendingFiles, setPendingFiles] = useState<File[]>([]);
  const [isDragging, setIsDragging] = useState(false);
  const [typingIndex, setTypingIndex] = useState<number | null>(null);
  const [typedChars, setTypedChars] = useState(0);
  const [chatMode, setChatMode] = useState<ChatMode>("normal");
  // Per-session question budget. Server is the source of truth: every /chat
  // response refreshes turnCount, and loadSession seeds it from the GET.
  // turnLimit comes from the server so we don't hardcode it in the UI.
  const [turnCount, setTurnCount] = useState<number>(0);
  const [turnLimit, setTurnLimit] = useState<number>(20);
  // Share state. sharedToken is null when the chat isn't shared. shareOpen
  // controls the visibility of the Share modal.
  const [sharedToken, setSharedToken] = useState<string | null>(null);
  const [showHelp, setShowHelp] = useState(false);
  // share dialog (targeted sharing) — เลือกผู้รับ
  const [shareOpen, setShareOpen] = useState(false);
  const [shareBusy, setShareBusy] = useState(false);
  const [shareUsers, setShareUsers] = useState<ShareUser[]>([]);
  const [shareSel, setShareSel] = useState<Set<number>>(new Set());
  // Index of the bot message whose answer was just copied (for a transient
  // "คัดลอกแล้ว" tick). Optional 👎 reason modal target.
  const [copiedMsgIdx, setCopiedMsgIdx] = useState<number | null>(null);
  const [reasonTarget, setReasonTarget] = useState<{
    index: number;
    messageId: number;
  } | null>(null);
  const scrollRef = useRef<HTMLDivElement>(null);
  const fileInputRef = useRef<HTMLInputElement>(null);
  const inputRef = useRef<HTMLTextAreaElement>(null);
  const abortRef = useRef<AbortController | null>(null);
  // the answer being asked for (its client id) — หยุด names it to the server
  const turnIdRef = useRef<string | null>(null);
  // an answer the server is still finishing for the chat on screen (its tab
  // was reloaded/closed mid-answer) — shown as pending, หยุด stops it
  const resumeRef = useRef<string | null>(null);
  const inputValRef = useRef("");
  // the question on its way: a 401 that answers it keeps it as the draft
  const lastSentRef = useRef("");
  useEffect(() => {
    inputValRef.current = input;
  }, [input]);
  // Bumped whenever another chat (or a new one) is put on screen — see leaveView.
  const viewSeq = useRef(0);
  const currentSidRef = useRef<number | null>(null);
  useEffect(() => {
    currentSidRef.current = currentSid;
  }, [currentSid]);

  // Voice input (mic → Whisper → fill the input box). getUserMedia only works
  // on HTTPS or localhost, so the button is hidden on plain-HTTP origins.
  const [micSupported, setMicSupported] = useState(false);
  const [isRecording, setIsRecording] = useState(false);
  const [transcribing, setTranscribing] = useState(false);
  const mediaRecorderRef = useRef<MediaRecorder | null>(null);
  const audioChunksRef = useRef<Blob[]>([]);

  useEffect(() => {
    setMicSupported(
      typeof navigator !== "undefined" &&
        !!navigator.mediaDevices?.getUserMedia &&
        typeof window !== "undefined" &&
        typeof window.MediaRecorder !== "undefined",
    );
  }, []);

  useEffect(() => {
    if (!getToken()) {
      goSignIn(); // our login page, or the MI portal for a browser that came from it
      return;
    }
    setRole(getRole());
    setUsername(getUsername());
    // the role from sign-in may be stale (an admin demoted since)
    getUiConfig()
      .then((c) => {
        if (c.role) {
          rememberRole(c.role);
          setRole(c.role);
        }
      })
      .catch(() => {});
    // a message typed before the session ran out comes back after sign-in
    const draft = takeDraft();
    if (draft) setInput(draft);
    setDraftSource(() => (inputValRef.current.trim() ? inputValRef.current : lastSentRef.current));
    // V4.2: show "ความจำของฉัน" only when memory is on for this user.
    getMemory()
      .then((m) => setMemoryAvailable(m.available))
      .catch(() => setMemoryAvailable(false));
    refreshSessions();
    // Every user — not just admins — sees the team's shared chats.
    refreshSharedTeamSessions();

    // Deep-link support: /chat?sid=N opens a specific session immediately.
    // Used by the fork flow (/chat/shared/{token}/fork redirects here) so
    // the user lands in the cloned chat instead of an empty new chat screen.
    //
    // Read directly from window.location instead of next/navigation's
    // useSearchParams to avoid the Next.js 16 static-prerender requirement
    // that useSearchParams sit inside a Suspense boundary — this useEffect
    // only runs client-side, so window.location is always defined here.
    if (typeof window !== "undefined") {
      const sidParam = new URLSearchParams(window.location.search).get("sid");
      if (sidParam) {
        const sid = parseInt(sidParam, 10);
        if (!Number.isNaN(sid)) {
          loadSession(sid);
          window.history.replaceState({}, "", "/chat");
        }
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [router]);

  useEffect(() => {
    if (role === "admin") refreshTeamSessions();
  }, [role]);


  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, typedChars, sending]);

  // Auto-resize chat input textarea based on content (capped at ~10 lines).
  useEffect(() => {
    const ta = inputRef.current;
    if (!ta) return;
    ta.style.height = "auto";
    ta.style.height = `${Math.min(ta.scrollHeight, 240)}px`;
  }, [input]);

  function handleInputKeyDown(e: React.KeyboardEvent<HTMLTextAreaElement>) {
    // Enter alone sends; Shift+Enter inserts newline.
    // isComposing prevents accidental send while typing Thai via IME.
    if (e.key === "Enter" && !e.shiftKey && !e.nativeEvent.isComposing) {
      e.preventDefault();
      e.currentTarget.closest("form")?.requestSubmit();
    }
  }

  // Typewriter effect — only animates the currently-streaming bot message.
  useEffect(() => {
    if (typingIndex === null) return;
    const msg = messages[typingIndex];
    if (!msg || msg.role !== "bot") {
      setTypingIndex(null);
      return;
    }
    if (typedChars >= msg.text.length) {
      setTypingIndex(null);
      return;
    }
    // Chunk size scales with message length so long answers don't take forever.
    const step = msg.text.length > 400 ? 4 : msg.text.length > 150 ? 2 : 1;
    const timer = setTimeout(() => {
      setTypedChars((c) => Math.min(c + step, msg.text.length));
    }, 14);
    return () => clearTimeout(timer);
  }, [typingIndex, typedChars, messages]);

  async function refreshSessions() {
    try {
      const list = await api<Session[]>("/chat/sessions");
      setSessions(list);
    } catch {
      // ignore
    }
  }

  async function refreshTeamSessions() {
    try {
      const list = await api<TeamSession[]>("/admin/chat-history");
      setTeamSessions(list);
    } catch {
      // ignore
    }
  }

  async function refreshSharedTeamSessions() {
    try {
      const list = await api<SharedTeamSession[]>("/chat/shared-sessions");
      setSharedTeamSessions(list);
    } catch {
      // ignore — endpoint is postgres-only; on sqlite it 501s and we just
      // render an empty panel.
    }
  }

  type LoadedMessage = {
    id?: number;
    question: string;
    answer: string;
    source: string;
    attachments?: Attachment[];
    source_knowledge_id?: number | null;
    source_file?: string | null;
    my_vote?: "up" | "down" | null;
  };

  function hydrateMessages(loaded: LoadedMessage[]): Msg[] {
    const result: Msg[] = [];
    for (const m of loaded) {
      // Attachments live on the chat_history row (which holds both Q and A).
      // Bot output (AI images, Code Interpreter files) belongs on the bot
      // bubble; everything else is a user upload.
      const atts = splitAttachments(m.source, m.attachments);
      result.push({
        role: "user",
        text: m.question,
        attachments: atts.user,
      });
      result.push({
        role: "bot",
        text: m.answer,
        source: m.source,
        source_knowledge_id: m.source_knowledge_id ?? null,
        source_file: m.source_file ?? null,
        question: m.question,
        id: m.id,
        myVote: m.my_vote ?? null,
        attachments: atts.bot.length > 0 ? atts.bot : undefined,
      });
    }
    return result;
  }

  // Leave the chat on screen: an answer still coming in carries on in the
  // background (the server saves it) without writing into the next chat.
  function leaveView() {
    viewSeq.current++;
    abortRef.current = null;
    turnIdRef.current = null;
    resumeRef.current = null;
    setSending(false);
  }

  // An answer for a chat that is no longer on screen: when it lands in the
  // chat being looked at again, show it (from the server).
  function landedElsewhere(sid: number) {
    if (currentSidRef.current === sid) loadSession(sid);
  }

  async function loadSession(sid: number) {
    leaveView();
    setCurrentSid(sid);
    setSearchResults(null);
    setReadOnlyOwner(null);
    setReadOnlyToken(null);
    setTypingIndex(null);
    try {
      const data = await api<{
        messages: LoadedMessage[];
        mode?: ChatMode;
        turn_count?: number;
        shared_token?: string | null;
        pending?: { id: string; question: string } | null;
      }>(`/chat/sessions/${sid}`);
      setMessages(hydrateMessages(data.messages));
      if (data.pending) followPending(sid, data.pending);
      // Restore the toggle to whatever mode the user was last in on this session.
      // While company mode is disabled, coerce any old company-mode chat to
      // normal so the banner never resurfaces.
      setChatMode(
        COMPANY_MODE_ENABLED && data.mode === "company" ? "company" : "normal",
      );
      // Reseed the per-session counter from server so the UI is correct even
      // if the user reopens a chat from another tab/device.
      setTurnCount(data.turn_count ?? 0);
      setSharedToken(data.shared_token ?? null);
    } catch {
      setMessages([]);
      setChatMode("normal");
      setTurnCount(0);
      setSharedToken(null);
    }
  }

  // The server is still finishing an answer for this chat (the page was
  // reloaded or closed mid-answer): show it as pending, check every few
  // seconds, and show the saved answer once it lands.
  async function followPending(sid: number, p: { id: string; question: string }) {
    const view = viewSeq.current;
    resumeRef.current = p.id;
    setSending(true);
    setMessages((m) => [
      ...m,
      { role: "user", text: p.question },
      { role: "bot", text: "", question: p.question, streaming: true, agentStatus: "กำลังตอบต่อจากครั้งก่อน…" },
    ]);
    for (;;) {
      await new Promise((r) => setTimeout(r, 3000));
      if (viewSeq.current !== view) return;
      let data: { messages: LoadedMessage[]; turn_count?: number; pending?: unknown };
      try {
        data = await api(`/chat/sessions/${sid}`);
      } catch {
        continue; // offline for a moment — try again
      }
      if (viewSeq.current !== view) return;
      if (data.pending) continue;
      resumeRef.current = null;
      setSending(false);
      setMessages(hydrateMessages(data.messages));
      setTurnCount(data.turn_count ?? 0);
      return;
    }
  }

  async function loadTeamSession(sid: number, owner: string) {
    leaveView();
    setCurrentSid(sid);
    setSearchResults(null);
    setReadOnlyOwner(owner);
    setReadOnlyToken(null);
    setTypingIndex(null);
    setChatMode("normal");
    try {
      const data = await api<{ messages: LoadedMessage[] }>(`/admin/chat-history/${sid}`);
      setMessages(hydrateMessages(data.messages));
    } catch {
      setMessages([]);
    }
  }

  // Open a teammate's shared chat read-only via its share token (any user).
  // Unlike loadTeamSession (admin-only /admin endpoint) this goes through the
  // public /chat/shared/{token} route and keeps the token so the user can fork.
  async function loadSharedTeamSession(
    sid: number,
    owner: string,
    token: string,
  ) {
    leaveView();
    setCurrentSid(sid);
    setSearchResults(null);
    setReadOnlyOwner(owner);
    setReadOnlyToken(token);
    setTypingIndex(null);
    try {
      const data = await api<{
        messages: LoadedMessage[];
        mode?: ChatMode;
      }>(`/chat/shared/${token}`);
      setMessages(hydrateMessages(data.messages));
      setChatMode(
        data.mode === "company" ? "company" : "normal",
      );
    } catch {
      // The owner revoked the share (or deleted the chat) since the panel was
      // last refreshed — the token no longer resolves. Tell the user, drop the
      // read-only view, and re-fetch the list so the stale entry disappears.
      setReadOnlyOwner(null);
      setReadOnlyToken(null);
      setCurrentSid(null);
      setMessages([]);
      setChatMode("normal");
      setAlertMsg(`${owner} ยกเลิกการแชร์แชทนี้แล้ว — เปิดดูไม่ได้อีก`);
      refreshSharedTeamSessions();
    }
  }

  // Clone the shared chat being viewed into the user's own session list, then
  // jump into the editable copy.
  async function handleForkInline() {
    if (!readOnlyToken || forkingInline) return;
    setForkingInline(true);
    try {
      const { session_id } = await forkSharedSession(readOnlyToken);
      setReadOnlyOwner(null);
      setReadOnlyToken(null);
      await refreshSessions();
      await loadSession(session_id);
    } catch (e: unknown) {
      setAlertMsg(
        "รับเป็นแชทของฉันไม่สำเร็จ: " +
          (e instanceof Error ? e.message : "เกิดข้อผิดพลาด"),
      );
    } finally {
      setForkingInline(false);
    }
  }

  // Owner removes their own chat from the team-shared panel (keeps the chat,
  // just kills the link). Admins use the hard-delete flow instead.
  async function unshareFromPanel(sid: number) {
    try {
      await revokeSessionShare(sid);
      if (currentSid === sid && readOnlyToken) {
        setReadOnlyOwner(null);
        setReadOnlyToken(null);
        setCurrentSid(null);
        setMessages([]);
      }
      if (sid === currentSid) setSharedToken(null);
      refreshSharedTeamSessions();
    } catch (e: unknown) {
      setAlertMsg(
        "ยกเลิกการแชร์ไม่สำเร็จ: " + (e instanceof Error ? e.message : ""),
      );
    }
  }

  // 👍/👎 on a bot answer. Optimistically flips the highlight, then persists.
  // Toggling off (clicking the same vote again) isn't supported server-side
  // yet, so the UI just re-sends the same vote — harmless.
  async function castVote(
    index: number,
    messageId: number,
    vote: "up" | "down",
    reason?: string,
  ) {
    setMessages((m) => {
      const copy = [...m];
      if (copy[index]) copy[index] = { ...copy[index], myVote: vote };
      return copy;
    });
    try {
      await sendFeedback(messageId, vote, reason);
    } catch (e: unknown) {
      setAlertMsg(
        "ส่งความคิดเห็นไม่สำเร็จ: " + (e instanceof Error ? e.message : ""),
      );
    }
  }

  function onThumb(index: number, messageId: number, vote: "up" | "down") {
    castVote(index, messageId, vote);
    // 👎 records immediately; then offer an optional reason to give admins
    // context (the answer is already queued for review either way).
    if (vote === "down") setReasonTarget({ index, messageId });
  }

  async function copyAnswer(index: number, text: string) {
    try {
      await navigator.clipboard.writeText(text);
    } catch {
      const ta = document.createElement("textarea");
      ta.value = text;
      document.body.appendChild(ta);
      ta.select();
      try {
        document.execCommand("copy");
      } catch {
        // ignore
      }
      ta.remove();
    }
    setCopiedMsgIdx(index);
    setTimeout(
      () => setCopiedMsgIdx((c) => (c === index ? null : c)),
      1500,
    );
  }

  async function exportXlsx(text: string) {
    try {
      await exportAnswerXlsx({ content: text });
    } catch (e: unknown) {
      setAlertMsg(
        "Export Excel ไม่สำเร็จ: " + (e instanceof Error ? e.message : ""),
      );
    }
  }

  async function exportPdf(m: Msg) {
    try {
      await exportAnswerPdf({ content: m.text, userQuestion: m.question });
    } catch (e: unknown) {
      setAlertMsg(
        "Export PDF ไม่สำเร็จ: " + (e instanceof Error ? e.message : ""),
      );
    }
  }

  async function exportDocx(text: string) {
    try {
      await exportAnswerDocx({ content: text });
    } catch (e: unknown) {
      setAlertMsg(
        "Export Word ไม่สำเร็จ: " + (e instanceof Error ? e.message : ""),
      );
    }
  }

  function newChat(mode: ChatMode = "normal") {
    leaveView();
    setCurrentSid(null);
    setMessages([]);
    setSearchResults(null);
    setReadOnlyOwner(null);
    setReadOnlyToken(null);
    setInput("");
    setPendingFiles([]);
    setTypingIndex(null);
    setChatMode(mode);
    setTurnCount(0);
    setSharedToken(null);
  }

  // เปิด dialog แชร์ — admin: เลือกผู้รับได้; user ปกติ: copy link อย่างเดียว
  async function handleShareToggle() {
    if (!currentSid) return;
    setShareBusy(true);
    setShareOpen(true);
    try {
      if (role === "admin") {
        const [users, current] = await Promise.all([
          listShareableUsers(),
          getSessionRecipients(currentSid),
        ]);
        setShareUsers(users);
        setShareSel(new Set(current));
      } else if (!sharedToken) {
        // user ปกติ: สร้างลิงก์ (link-only) ถ้ายังไม่ได้แชร์ -> ลิงก์โผล่ให้คัดลอก
        const { token } = await shareSession(currentSid, []);
        setSharedToken(token);
        refreshSharedTeamSessions();
      }
    } catch (e: unknown) {
      setAlertMsg("เปิดการแชร์ไม่สำเร็จ: " + (e instanceof Error ? e.message : ""));
      setShareOpen(false);
    } finally {
      setShareBusy(false);
    }
  }

  async function unshareCurrent() {
    if (!currentSid) return;
    setShareBusy(true);
    try {
      await revokeSessionShare(currentSid);
      setSharedToken(null);
      refreshSharedTeamSessions();
      setShareOpen(false);
    } catch (e: unknown) {
      setAlertMsg("ยกเลิกการแชร์ไม่สำเร็จ: " + (e instanceof Error ? e.message : ""));
    } finally {
      setShareBusy(false);
    }
  }

  async function saveShare() {
    if (!currentSid) return;
    setShareBusy(true);
    try {
      const { token } = await shareSession(currentSid, [...shareSel]);
      setSharedToken(token); // null ถ้าไม่ได้เลือกใคร = ยกเลิกแชร์
      refreshSharedTeamSessions();
      // แชร์สำเร็จ -> เปิด modal ค้างไว้เพื่อให้คัดลอกลิงก์ได้; ยกเลิกแชร์ -> ปิด
      if (!token) setShareOpen(false);
    } catch (e: unknown) {
      setAlertMsg("ทำรายการแชร์ไม่สำเร็จ: " + (e instanceof Error ? e.message : ""));
    } finally {
      setShareBusy(false);
    }
  }

  function addFiles(files: File[]) {
    if (readOnlyOwner) return;

    const valid: File[] = [];

    for (const f of files) {
      if (f.size > 100 * 1024 * 1024) {
        setAlertMsg(`ไฟล์ "${f.name}" ใหญ่เกิน 100MB`);
        continue;
      }

      if (!isAcceptedFile(f)) {
        setAlertMsg(unsupportedFileMessage(f));
        continue;
      }

      valid.push(f);
    }

    if (valid.length === 0) return;

    setPendingFiles((prev) => {
      const next = [...prev, ...valid].slice(0, 5);

      if (prev.length + valid.length > 5) {
        setAlertMsg("แนบไฟล์ได้สูงสุด 5 ไฟล์ต่อข้อความ");
      }

      return next;
    });
  }

  function handleFilePick(e: React.ChangeEvent<HTMLInputElement>) {
    addFiles(Array.from(e.target.files ?? []));
    if (fileInputRef.current) fileInputRef.current.value = "";
  }

  function handleDragOver(e: React.DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();

    if (readOnlyOwner || sending) return;

    e.dataTransfer.dropEffect = "copy";
    setIsDragging(true);
  }

  function handleDragLeave(e: React.DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();

    const currentTarget = e.currentTarget;
    const relatedTarget = e.relatedTarget as Node | null;

    if (!relatedTarget || !currentTarget.contains(relatedTarget)) {
      setIsDragging(false);
    }
  }

  function handleDrop(e: React.DragEvent<HTMLDivElement>) {
    e.preventDefault();
    e.stopPropagation();

    setIsDragging(false);

    if (readOnlyOwner || sending) return;

    addFiles(Array.from(e.dataTransfer.files ?? []));
  }

  // Ctrl+V / Cmd+V paste of an image from the clipboard (e.g. a screenshot).
  // Clipboard images arrive unnamed, so we give them a friendly filename.
  // Only preventDefault when we actually grabbed an image, so normal text
  // paste keeps working.
  function handlePaste(e: React.ClipboardEvent<HTMLTextAreaElement>) {
    if (readOnlyOwner || sending) return;

    const items = e.clipboardData?.items;
    if (!items) return;

    const images: File[] = [];
    for (const item of Array.from(items)) {
      if (item.kind === "file" && item.type.startsWith("image/")) {
        const blob = item.getAsFile();
        if (!blob) continue;
        const ext = (blob.type.split("/")[1] || "png").split("+")[0];
        images.push(
          new File([blob], `pasted-${Date.now()}-${images.length + 1}.${ext}`, {
            type: blob.type,
          }),
        );
      }
    }

    if (images.length > 0) {
      e.preventDefault();
      addFiles(images);
    }
  }

  function removePendingFile(idx: number) {
    setPendingFiles((prev) => prev.filter((_, i) => i !== idx));
  }

  // Mic button: click to start recording, click again to stop → transcribe →
  // append the text into the input box (user reviews/edits before sending).
  async function toggleRecording() {
    if (readOnlyOwner || transcribing) return;

    if (isRecording) {
      mediaRecorderRef.current?.stop();
      return;
    }

    if (!micSupported) {
      setAlertMsg(
        "อัดเสียงในเบราว์เซอร์ต้องใช้ HTTPS — ตอนนี้ยังใช้ไม่ได้ค่ะ " +
          "ลองแนบไฟล์เสียงแทน (ปุ่ม 📎) ระบบจะถอดเสียง+สรุปให้",
      );
      return;
    }

    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      const mr = new MediaRecorder(stream);
      audioChunksRef.current = [];
      mr.ondataavailable = (e) => {
        if (e.data.size > 0) audioChunksRef.current.push(e.data);
      };
      mr.onstop = async () => {
        stream.getTracks().forEach((t) => t.stop());
        setIsRecording(false);
        const blob = new Blob(audioChunksRef.current, {
          type: mr.mimeType || "audio/webm",
        });
        if (blob.size === 0) return;
        setTranscribing(true);
        try {
          const text = await transcribeAudio(blob);
          if (text) {
            setInput((prev) => (prev ? prev + " " : "") + text);
            inputRef.current?.focus();
          } else {
            setAlertMsg("ไม่พบข้อความจากเสียง ลองพูดใหม่อีกครั้งค่ะ");
          }
        } catch (e) {
          setAlertMsg(e instanceof Error ? e.message : "ถอดเสียงไม่สำเร็จ");
        } finally {
          setTranscribing(false);
        }
      };
      mediaRecorderRef.current = mr;
      mr.start();
      setIsRecording(true);
    } catch {
      setAlertMsg("ไม่สามารถเข้าถึงไมโครโฟน — กรุณาอนุญาตสิทธิ์ไมค์ในเบราว์เซอร์");
    }
  }

  function exitReadOnly() {
    leaveView();
    setReadOnlyOwner(null);
    setReadOnlyToken(null);
    setCurrentSid(null);
    setMessages([]);
  }

  async function send(e: React.FormEvent) {
    e.preventDefault();
    const text = input.trim();
    if ((!text && pendingFiles.length === 0) || sending || readOnlyOwner) return;
    const tooLong = messageTooLong(text);
    if (tooLong) return setAlertMsg(tooLong);

    const filesToSend = pendingFiles;
    const optimisticAtts: Attachment[] = filesToSend.map((f, i) => ({
      id: -(i + 1),
      filename: f.name,
      content_type: f.type,
      size_bytes: f.size,
      previewUrl: f.type.startsWith("image/")
        ? URL.createObjectURL(f)
        : undefined,
    }));
    setMessages((m) => [
      ...m,
      { role: "user", text: text || "[ไฟล์แนบ]", attachments: optimisticAtts },
    ]);
    setInput("");
    setPendingFiles([]);
    setSending(true);

    // Keep keyboard focus on the textarea so the user can immediately type
    // the next question while the bot is still streaming — matches ChatGPT's
    // type-ahead UX. Without this the input loses focus after submit and
    // the user has to click back into it before typing.
    inputRef.current?.focus();

    const controller = new AbortController();
    abortRef.current = controller;
    const clientId = newClientId();
    turnIdRef.current = clientId;
    lastSentRef.current = text;
    const view = viewSeq.current;

    try {
      // Files use the classic non-stream path (vision model, different shape).
      // Plain text questions stream token-by-token; on any startup failure
      // (e.g. sqlite → 501) we transparently fall back to non-stream.
      if (filesToSend.length > 0) {
        await runNonStream(text, filesToSend, controller, view, clientId);
      } else {
        await runStreaming(text, controller, view, clientId);
      }
    } finally {
      if (viewSeq.current === view) {
        setSending(false);
        abortRef.current = null;
        turnIdRef.current = null;
      }
      lastSentRef.current = "";
    }
  }

  // Classic request/response: wait for the full answer, then fake-type it out.
  async function runNonStream(
    text: string,
    filesToSend: File[],
    controller: AbortController,
    view: number,
    clientId?: string,
  ) {
    const here = () => viewSeq.current === view;
    try {
      const res = await sendChat({
        message: text,
        sessionId: currentSid,
        files: filesToSend,
        mode: chatMode,
        signal: controller.signal,
        clientId,
      });
      refreshSessions();
      if (role === "admin") refreshTeamSessions();
      if (!here()) return landedElsewhere(res.session_id);
      let newBotIdx = 0;
      setMessages((m) => {
        const copy = [...m];
        const lastUserIdx = copy.length - 1;
        // For an image RESULT (generate/edit from an attached reference), the
        // returned attachment is the produced image → it belongs on the bot
        // bubble. Keep the user's optimistic upload on their own bubble.
        // Otherwise (normal file upload) echo the persisted uploads there;
        // Code Interpreter outputs (generated) go on the bot bubble.
        const isImageResult =
          res.source === "image_edit" || res.source === "image_gen";
        const atts = splitAttachments(res.source, res.attachments);
        if (
          filesToSend.length > 0 &&
          copy[lastUserIdx]?.role === "user" &&
          !isImageResult
        ) {
          copy[lastUserIdx] = { ...copy[lastUserIdx], attachments: atts.user };
        }
        copy.push({
          role: "bot",
          text: res.answer,
          source: res.source,
          source_knowledge_id: res.source_knowledge_id ?? null,
          source_file: res.source_file ?? null,
          question: text,
          id: res.message_id ?? undefined,
          myVote: null,
          attachments: atts.bot.length > 0 ? atts.bot : undefined,
        });
        newBotIdx = copy.length - 1;
        return copy;
      });
      setTypedChars(0);
      setTypingIndex(newBotIdx);
      setCurrentSid(res.session_id);
      if (typeof res.turn_count === "number") setTurnCount(res.turn_count);
      if (typeof res.turn_limit === "number") setTurnLimit(res.turn_limit);
    } catch (e: unknown) {
      if (!here()) return;
      const isAbort = e instanceof DOMException && e.name === "AbortError";
      setMessages((m) => [
        ...m,
        {
          role: "bot",
          text: isAbort
            ? "ยกเลิกการถามแล้ว"
            : `⚠️ ${friendlyError(e)}`,
        },
      ]);
    }
  }

  // Real server streaming: append an empty bot bubble (flagged streaming), then
  // fill it as tokens arrive. The streaming bubble is always the LAST message
  // (concurrent sends are blocked by `sending`), so we target it by position
  // inside the state updater — no fragile index captured before render.
  async function runStreaming(text: string, controller: AbortController, view: number, clientId?: string) {
    const here = () => viewSeq.current === view;
    setMessages((m) => [
      ...m,
      { role: "bot", text: "", source: "", question: text, myVote: null, streaming: true },
    ]);
    // Every screen update below: only while this chat is still the one shown.
    const setMessagesHere: typeof setMessages = (u) => {
      if (here()) setMessages(u);
    };

    // Update the trailing bot bubble. Guards on role so we never touch a user
    // message if the array shape is unexpected.
    const patchLastBot = (patch: Partial<Msg>) =>
      setMessagesHere((m) => {
        const copy = [...m];
        const last = copy.length - 1;
        if (copy[last]?.role === "bot") copy[last] = { ...copy[last], ...patch };
        return copy;
      });
    const appendLastBot = (t: string) =>
      setMessagesHere((m) => {
        const copy = [...m];
        const last = copy.length - 1;
        if (copy[last]?.role === "bot") {
          copy[last] = { ...copy[last], text: copy[last].text + t };
        }
        return copy;
      });

    let receivedAny = false;
    try {
      await sendChatStream(
        {
          message: text,
          sessionId: currentSid,
          mode: chatMode,
          signal: controller.signal,
          clientId,
        },
        {
          onDelta: (t) => {
            receivedAny = true;
            appendLastBot(t);
          },
          onStatus: (state) => {
            // Backend signals the slow image-generation step — swap the
            // "thinking" dots for a "creating image" placeholder.
            if (state === "generating_image") patchLastBot({ generatingImage: true });
            else if (AGENT_STATUS_LABELS[state]) patchLastBot({ agentStatus: AGENT_STATUS_LABELS[state] });
          },
          onDone: (meta) => {
            refreshSessions();
            if (role === "admin") refreshTeamSessions();
            if (!here()) return landedElsewhere(meta.session_id);
            patchLastBot({
              source: meta.source,
              source_knowledge_id: meta.source_knowledge_id ?? null,
              source_file: meta.source_file ?? null,
              id: meta.message_id ?? undefined,
              streaming: false,
              generatingImage: false,
              agentStatus: undefined,
              // AI-generated image (source="image_gen") rides along on the
              // done event so it renders inline on this bot bubble.
              ...(meta.attachments && meta.attachments.length > 0
                ? { attachments: meta.attachments }
                : {}),
            });
            setCurrentSid(meta.session_id);
            if (typeof meta.turn_count === "number") setTurnCount(meta.turn_count);
            if (typeof meta.turn_limit === "number") setTurnLimit(meta.turn_limit);
          },
          onError: (detail) => {
            receivedAny = true;
            // Append so any partial answer already streamed isn't lost.
            setMessagesHere((m) => {
              const copy = [...m];
              const last = copy.length - 1;
              if (copy[last]?.role === "bot") {
                const sep = copy[last].text ? "\n\n" : "";
                copy[last] = {
                  ...copy[last],
                  text: copy[last].text + sep + `⚠️ ${detail}`,
                  streaming: false,
                };
              }
              return copy;
            });
          },
        },
      );
    } catch (e: unknown) {
      const isAbort = e instanceof DOMException && e.name === "AbortError";
      if (isAbort) {
        setMessagesHere((m) => {
          const copy = [...m];
          const last = copy.length - 1;
          if (copy[last]?.role === "bot" && !copy[last].text) {
            copy[last] = { ...copy[last], text: "ยกเลิกการถามแล้ว" };
          }
          return copy;
        });
      } else if (e instanceof StreamStartError && e.status !== 501) {
        // refused (too many requests, chat full…): say why, in Thai
        patchLastBot({ text: `⚠️ ${e.message}` });
      } else if (!receivedAny) {
        // Stream never produced anything (e.g. 501 on sqlite, network) — drop
        // the empty bubble and retry through the classic non-stream path.
        if (!here()) return;
        setMessages((m) => {
          const copy = [...m];
          const last = copy.length - 1;
          if (copy[last]?.role === "bot" && !copy[last].text) copy.splice(last, 1);
          return copy;
        });
        await runNonStream(text, [], controller, view, clientId);
        return;
      } else {
        // the connection dropped mid-answer; the server finishes and saves it
        appendLastBot("\n\n⚠️ " + CONNECTION_LOST_NOTE);
      }
    } finally {
      // Belt-and-suspenders: never leave the trailing bubble stuck "streaming".
      setMessagesHere((m) => {
        const copy = [...m];
        const last = copy.length - 1;
        if (copy[last]?.role === "bot" && copy[last].streaming) {
          copy[last] = { ...copy[last], streaming: false };
        }
        return copy;
      });
    }
  }

  function cancelSend() {
    // หยุด: tell the server first (closing the connection alone no longer
    // stops an answer — a reload or closed tab must not), then let go of it
    const id = turnIdRef.current ?? resumeRef.current;
    if (id) stopTurn(id);
    abortRef.current?.abort();
  }

  async function performRename(sid: number, newTitle: string) {
    try {
      await api(`/chat/sessions/${sid}`, {
        method: "PATCH",
        body: JSON.stringify({ title: newTitle }),
      });
      refreshSessions();
    } catch (e: unknown) {
      setAlertMsg("เปลี่ยนชื่อไม่สำเร็จ: " + (e instanceof Error ? e.message : ""));
    }
  }

  async function performDelete(sid: number) {
    try {
      await api(`/chat/sessions/${sid}`, { method: "DELETE" });
      if (sid === currentSid) newChat();
      refreshSessions();
    } catch (e: unknown) {
      setAlertMsg("ลบไม่สำเร็จ: " + (e instanceof Error ? e.message : ""));
    }
  }

  async function performAdminDelete(sid: number) {
    try {
      await api(`/admin/chat-history/${sid}`, { method: "DELETE" });
      if (sid === currentSid && readOnlyOwner) {
        exitReadOnly();
      }
      refreshTeamSessions();
      refreshSharedTeamSessions();
    } catch (e: unknown) {
      setAlertMsg("ลบไม่สำเร็จ: " + (e instanceof Error ? e.message : ""));
    }
  }

  async function performToggleSave(sid: number, currentSaved: boolean) {
    try {
      await api(`/chat/sessions/${sid}/save`, {
        method: "PATCH",
        body: JSON.stringify({ is_saved: !currentSaved }),
      });
      refreshSessions();
    } catch (e: unknown) {
      setAlertMsg("บันทึกไม่สำเร็จ: " + (e instanceof Error ? e.message : ""));
    }
  }

  function exportSession(sid: number) {
    const token = getToken();
    fetch(`${API_BASE}/chat/sessions/${sid}/export`, {
      headers: { Authorization: `Bearer ${token}` },
    })
      .then((r) => r.blob())
      .then((b) => {
        const a = document.createElement("a");
        a.href = URL.createObjectURL(b);
        a.download = `session-${sid}.csv`;
        a.click();
      });
  }

  async function runSearch(e: React.FormEvent) {
    e.preventDefault();
    const q = search.trim();
    if (!q) {
      setSearchResults(null);
      return;
    }
    try {
      const hits = await api<SearchHit[]>(`/chat/search?q=${encodeURIComponent(q)}`);
      setSearchResults(hits);
    } catch {
      setSearchResults([]);
    }
  }

  function logout() {
    const dest = signOut(); // back to the MI portal for an SSO user
    if (dest.startsWith("/")) router.replace(dest);
    else window.location.href = dest;
  }

  const groups = groupBySaved(sessions);
  const teamByUser = groupByUser(teamSessions);
  const sharedByUser = groupByUser(sharedTeamSessions);
  const currentTitle = currentSid
    ? readOnlyOwner
      ? teamSessions.find((s) => s.id === currentSid)?.title ?? "บทสนทนา"
      : sessions.find((s) => s.id === currentSid)?.title ?? "แชท"
    : "แชทใหม่";

  return (
    <div
      className="relative flex h-screen w-full bg-surface2"
      onDragOver={handleDragOver}
      onDragLeave={handleDragLeave}
      onDrop={handleDrop}
    >
      {isDragging && !readOnlyOwner && !sending && (
        <div className="pointer-events-none absolute inset-0 z-50 flex items-center justify-center bg-purple-900/20 backdrop-blur-sm">
          <div className="rounded-3xl border-2 border-dashed border-purple-400 bg-white/95 px-10 py-8 text-center shadow-2xl">
            <Paperclip size={36} className="mx-auto mb-3 text-purple-500" />
            <p className="text-lg font-semibold text-purple-700">
              วางไฟล์ที่นี่เพื่อแนบในแชท
            </p>
            <p className="mt-1 text-sm text-muted">
              รองรับรูปภาพ, PDF, Word, Excel, PowerPoint และไฟล์ข้อความ สูงสุด 5 ไฟล์
            </p>
          </div>
        </div>
      )}

      {/* Sidebar */}
      <aside className="w-80 bg-gradient-to-b from-purple-500 via-purple-600 to-purple-700 flex flex-col shadow-2xl">
        <div className="p-4 space-y-2">
          <button
            onClick={() => newChat("normal")}
            className="w-full flex items-center justify-center gap-2 bg-white/10 hover:bg-white/20 text-white py-3 px-4 rounded-xl transition-all backdrop-blur-sm border border-white/20 shadow-lg"
          >
            <Plus size={20} />
            <span>แชทใหม่</span>
          </button>
          {COMPANY_MODE_ENABLED && (
            <button
              onClick={() => newChat("company")}
              className="w-full flex items-center justify-center gap-2 bg-amber-400/30 hover:bg-amber-400/50 text-white py-3 px-4 rounded-xl transition-all backdrop-blur-sm border border-amber-200/40 shadow-lg"
            >
              <span className="text-base">📘</span>
              <span>คู่มือบริษัท</span>
            </button>
          )}
        </div>

        <form onSubmit={runSearch} className="px-4 pb-3">
          <div className="relative">
            <Search
              className="absolute left-3 top-1/2 -translate-y-1/2 text-white/85"
              size={18}
            />
            <input
              type="text"
              value={search}
              onChange={(e) => setSearch(e.target.value)}
              placeholder="ค้นหาในประวัติ…"
              className="w-full pl-10 pr-4 py-2.5 bg-white/10 border border-white/20 rounded-lg text-white placeholder-white/70 focus:outline-none focus:ring-2 focus:ring-white/30 transition-all backdrop-blur-sm text-sm"
            />
          </div>
        </form>

        {/* Team chat — admin only */}
        {role === "admin" && (
          <div className="px-4 pb-3">
            <button
              onClick={() => setTeamExpanded(!teamExpanded)}
              className="w-full flex items-center justify-between gap-2 bg-white/5 hover:bg-white/10 text-white hover:text-white py-2.5 px-3 rounded-lg transition-all border border-white/10"
            >
              <span className="flex items-center gap-2 text-sm">
                <Users size={16} />
                แชทของทีม
                <span className="bg-white/20 text-white text-xs px-1.5 py-0.5 rounded-full">
                  {teamSessions.length}
                </span>
              </span>
              {teamExpanded ? (
                <ChevronDown size={16} />
              ) : (
                <ChevronRight size={16} />
              )}
            </button>

            {teamExpanded && (
              <div className="mt-2 max-h-64 overflow-y-auto space-y-2 bg-black/20 rounded-lg p-2">
                {Object.entries(teamByUser).length === 0 && (
                  <p className="text-white/85 text-xs text-center py-3">
                    ยังไม่มีบทสนทนา
                  </p>
                )}
                {Object.entries(teamByUser).map(([uname, list]) => (
                  <div key={uname}>
                    <div className="text-white/85 text-xs px-2 py-1 flex items-center justify-between">
                      <span className="font-medium">{uname}</span>
                      <span className="bg-white/10 text-white text-[10px] px-1.5 rounded">
                        {list.length}
                      </span>
                    </div>
                    {list.map((s) => {
                      const active = s.id === currentSid && readOnlyOwner === uname;
                      return (
                        <div
                          key={s.id}
                          onClick={() => loadTeamSession(s.id, uname)}
                          className={`group w-full flex items-center gap-2 px-2 py-1.5 rounded text-left transition-all text-xs cursor-pointer ${
                            active
                              ? "bg-purple-400 text-white"
                              : "text-white hover:bg-white/10"
                          }`}
                          title={s.title}
                        >
                          <Eye size={12} className="flex-shrink-0 opacity-70" />
                          <span className="flex-1 truncate">{s.title}</span>
                          <button
                            onClick={(e) => {
                              e.stopPropagation();
                              setAdminDeleteTarget({
                                sid: s.id,
                                owner: uname,
                                title: s.title,
                              });
                            }}
                            className="hidden group-hover:flex p-0.5 text-white/85 hover:text-red-300 flex-shrink-0"
                            title={`ลบบทสนทนานี้ของ ${uname}`}
                          >
                            <Trash2 size={12} />
                          </button>
                        </div>
                      );
                    })}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}

        {/* Team shared chats — visible to EVERY user. Lists only chats people
            explicitly shared. View read-only + fork; you can unshare your own,
            admins can hard-delete any. */}
        <div className="px-4 pb-3">
          <button
            onClick={() => setSharedTeamExpanded(!sharedTeamExpanded)}
            className="w-full flex items-center justify-between gap-2 bg-white/5 hover:bg-white/10 text-white hover:text-white py-2.5 px-3 rounded-lg transition-all border border-white/10"
          >
            <span className="flex items-center gap-2 text-sm">
              <Share2 size={16} />
              แชร์ร่วมกันในทีม
              <span className="bg-white/20 text-white text-xs px-1.5 py-0.5 rounded-full">
                {sharedTeamSessions.length}
              </span>
            </span>
            {sharedTeamExpanded ? (
              <ChevronDown size={16} />
            ) : (
              <ChevronRight size={16} />
            )}
          </button>

          {sharedTeamExpanded && (
            <div className="mt-2 max-h-64 overflow-y-auto space-y-2 bg-black/20 rounded-lg p-2">
              {Object.entries(sharedByUser).length === 0 && (
                <p className="text-white/85 text-xs text-center py-3">
                  ยังไม่มีแชทที่ถูกแชร์
                </p>
              )}
              {Object.entries(sharedByUser).map(([uname, list]) => {
                const isMine = uname === username;
                return (
                  <div key={uname}>
                    <div className="text-white/85 text-xs px-2 py-1 flex items-center justify-between">
                      <span className="font-medium">
                        {uname}
                        {isMine && (
                          <span className="ml-1 text-purple-200">(คุณ)</span>
                        )}
                      </span>
                      <span className="bg-white/10 text-white text-[10px] px-1.5 rounded">
                        {list.length}
                      </span>
                    </div>
                    {list.map((s) => {
                      const active =
                        s.id === currentSid && readOnlyToken === s.shared_token;
                      return (
                        <div
                          key={s.id}
                          onClick={() =>
                            loadSharedTeamSession(s.id, uname, s.shared_token)
                          }
                          className={`group w-full flex items-center gap-2 px-2 py-1.5 rounded text-left transition-all text-xs cursor-pointer ${
                            active
                              ? "bg-purple-400 text-white"
                              : "text-white hover:bg-white/10"
                          }`}
                          title={s.title}
                        >
                          <Share2
                            size={12}
                            className="flex-shrink-0 opacity-70"
                          />
                          <span className="flex-1 truncate">{s.title}</span>
                          {isMine ? (
                            <button
                              onClick={(e) => {
                                e.stopPropagation();
                                unshareFromPanel(s.id);
                              }}
                              className="hidden group-hover:flex p-0.5 text-white/85 hover:text-amber-300 flex-shrink-0"
                              title="ยกเลิกการแชร์ (แชทยังอยู่ของคุณ)"
                            >
                              <Link2Off size={12} />
                            </button>
                          ) : (
                            role === "admin" && (
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setAdminDeleteTarget({
                                    sid: s.id,
                                    owner: uname,
                                    title: s.title,
                                  });
                                }}
                                className="hidden group-hover:flex p-0.5 text-white/85 hover:text-red-300 flex-shrink-0"
                                title={`ลบบทสนทนานี้ของ ${uname}`}
                              >
                                <Trash2 size={12} />
                              </button>
                            )
                          )}
                        </div>
                      );
                    })}
                  </div>
                );
              })}
            </div>
          )}
        </div>

        {/* Own sessions / search results */}
        <div className="flex-1 overflow-y-auto px-4 space-y-4">
          {searchResults ? (
            <div>
              <div className="mb-2 text-white/85 text-xs uppercase tracking-wide">
                ผลค้นหา {searchResults.length} รายการ
              </div>
              <div className="space-y-1">
                {searchResults.map((h) => (
                  <button
                    key={h.id}
                    onClick={() => {
                      setSearchResults(null);
                      setSearch("");
                      loadSession(h.session_id);
                    }}
                    className="w-full text-left bg-white/5 hover:bg-white/15 rounded-lg p-3 transition-all"
                  >
                    <div className="text-xs text-white/85 truncate">
                      {h.session_title}
                    </div>
                    <div className="text-white text-sm truncate mt-0.5">{h.question}</div>
                  </button>
                ))}
                {searchResults.length === 0 && (
                  <div className="text-white/85 text-sm px-1">ไม่พบ</div>
                )}
              </div>
            </div>
          ) : (
            Object.entries(groups).map(
              ([label, list]) => {
                const isOpen = folderOpen[label] ?? true;
                const isSavedFolder = label === "บันทึกไว้";
                return (
                  list.length > 0 && (
                  <div key={label} className="mb-3">
                    <button
                      onClick={() =>
                        setFolderOpen((prev) => ({ ...prev, [label]: !isOpen }))
                      }
                      className={`w-full flex items-center gap-2 mb-1.5 px-2 py-1.5 rounded-lg transition-all ${
                        isSavedFolder
                          ? "bg-yellow-400/15 hover:bg-yellow-400/25 border border-yellow-300/30"
                          : "bg-white/5 hover:bg-white/10 border border-white/10"
                      }`}
                    >
                      {isOpen ? (
                        <ChevronDown size={14} className="text-white/85 flex-shrink-0" />
                      ) : (
                        <ChevronRight size={14} className="text-white/85 flex-shrink-0" />
                      )}
                      {isSavedFolder ? (
                        isOpen ? (
                          <FolderOpen size={16} className="text-yellow-300 flex-shrink-0" />
                        ) : (
                          <Folder size={16} className="text-yellow-300 flex-shrink-0" />
                        )
                      ) : isOpen ? (
                        <FolderOpen size={16} className="text-white/85 flex-shrink-0" />
                      ) : (
                        <Folder size={16} className="text-white/85 flex-shrink-0" />
                      )}
                      <span className="flex-1 text-left text-white text-sm font-semibold">
                        {label}
                      </span>
                      <span className="text-xs text-white/85 bg-white/10 rounded-full px-2 py-0.5">
                        {list.length}
                      </span>
                    </button>
                    {isOpen && (
                    <div className="space-y-1 pl-3 border-l-2 border-white/10 ml-3">
                      {list.map((s) => {
                        const active = s.id === currentSid && !readOnlyOwner;
                        return (
                          <div
                            key={s.id}
                            onClick={() => loadSession(s.id)}
                            className={`group flex items-center gap-2 px-3 py-2.5 rounded-lg cursor-pointer transition-all ${
                              active
                                ? "bg-purple-400 text-white shadow-lg"
                                : "text-white hover:bg-white/10"
                            }`}
                          >
                            <MessageSquare size={16} className="flex-shrink-0" />
                            <span className="flex-1 truncate text-sm">{s.title}</span>
                            <div className="hidden group-hover:flex gap-1 flex-shrink-0">
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  performToggleSave(s.id, !!s.is_saved);
                                }}
                                className={`p-1 ${s.is_saved ? "text-yellow-300" : "text-white/85 hover:text-yellow-300"}`}
                                title={s.is_saved ? "เลิกบันทึก" : "บันทึกแชทนี้ไว้"}
                              >
                                {s.is_saved ? <BookmarkCheck size={14} /> : <Bookmark size={14} />}
                              </button>
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setRenameTarget(s);
                                }}
                                className="p-1 text-white/85 hover:text-white"
                                title="เปลี่ยนชื่อ"
                              >
                                <Pencil size={14} />
                              </button>
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  exportSession(s.id);
                                }}
                                className="p-1 text-white/85 hover:text-white"
                                title="ดาวน์โหลด CSV"
                              >
                                <Download size={14} />
                              </button>
                              <button
                                onClick={(e) => {
                                  e.stopPropagation();
                                  setDeleteTargetId(s.id);
                                }}
                                className="p-1 text-white/85 hover:text-red-300"
                                title="ลบ"
                              >
                                <Trash2 size={14} />
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                    )}
                  </div>
                  )
                );
              },
            )
          )}
        </div>

        {/* Profile + actions */}
        <div className="p-4 border-t border-white/20 space-y-2">
          <div className="flex items-center gap-3 px-2 py-2 rounded-xl bg-white/5 border border-white/10">
            <div className="w-10 h-10 rounded-xl bg-surface flex items-center justify-center shadow-md flex-shrink-0 overflow-hidden p-0.5">
              <img
                src="/Logo_siri.jpg"
                alt="Sirivatana"
                className="w-full h-full object-cover rounded-lg"
              />
            </div>
            <div className="flex-1 min-w-0">
              <p className="text-white text-sm font-medium truncate">
                {username ?? "—"}
              </p>
              <p className="text-white/85 text-xs">
                {role === "admin" ? "⭐ Administrator" : "User"}
              </p>
            </div>
          </div>
          {role === "admin" && (
            <button
              onClick={() => router.push("/admin")}
              className="w-full flex items-center gap-2 text-white hover:text-white hover:bg-white/10 py-2 px-3 rounded-lg transition-all text-sm"
            >
              <Settings size={16} />
              <span>Admin Dashboard</span>
            </button>
          )}
          <button
            onClick={() => router.push("/translate")}
            className="w-full flex items-center gap-2 text-white hover:text-white hover:bg-white/10 py-2 px-3 rounded-lg transition-all text-sm"
          >
            <FileText size={16} />
            <span>แปลเอกสาร</span>
          </button>
          {memoryAvailable && (
            <button
              onClick={() => setShowMemory(true)}
              className="w-full flex items-center gap-2 text-white hover:text-white hover:bg-white/10 py-2 px-3 rounded-lg transition-all text-sm"
            >
              <Brain size={16} />
              <span>ความจำของฉัน</span>
            </button>
          )}
          <ThemeToggle
            showLabel
            className="w-full flex items-center gap-2 text-white hover:text-white hover:bg-white/10 py-2 px-3 rounded-lg transition-all text-sm"
          />
          <button
            onClick={logout}
            className="w-full flex items-center gap-2 text-white hover:text-white hover:bg-white/10 py-2 px-3 rounded-lg transition-all text-sm"
          >
            <LogOut size={16} />
            <span>ออกจากระบบ</span>
          </button>
        </div>
      </aside>

      {/* Main */}
      <main className="flex-1 flex flex-col">
        <header className="bg-surface border-b border-line px-8 py-4 shadow-sm flex items-center justify-between gap-4">
          <h2 className="text-content font-medium truncate flex-1">{currentTitle}</h2>
          <div className="flex items-center gap-3">
            {HELP_PANEL_ENABLED && (
              <button
                onClick={() => setShowHelp(true)}
                className="flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm border border-line bg-surface text-content2 hover:bg-surface2 transition-all"
                title="ดูว่า SiriGPT ทำอะไรได้บ้าง"
              >
                <Lightbulb size={14} />
                <span className="hidden sm:inline">ทำอะไรได้บ้าง</span>
              </button>
            )}
            {!readOnlyOwner && currentSid !== null && (
              <TurnCounter count={turnCount} limit={turnLimit} onNewChat={() => newChat(chatMode)} />
            )}
            {!readOnlyOwner && currentSid !== null && messages.length > 0 && (
              <button
                onClick={handleShareToggle}
                className={`flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-sm transition-all border ${
                  sharedToken
                    ? "bg-green-50 text-green-700 border-green-300 hover:bg-green-100"
                    : "bg-surface text-content2 border-line hover:bg-surface2 hover:border-line"
                }`}
                title={sharedToken ? "แชทนี้ถูกแชร์อยู่ — กดเพื่อจัดการผู้รับ" : "แชร์แชทนี้ให้เพื่อน"}
              >
                <Share2 size={14} />
                <span>{sharedToken ? "แชร์อยู่" : "แชร์"}</span>
              </button>
            )}
            {readOnlyOwner && (
              <button
                onClick={exitReadOnly}
                className="flex items-center gap-1.5 px-3 py-1.5 bg-amber-50 hover:bg-amber-100 text-amber-700 rounded-lg text-sm transition-all border border-amber-200"
              >
                <X size={14} />
                ออกจากโหมดอ่าน
              </button>
            )}
            <div className="flex items-center gap-2.5 pl-2 pr-4 py-1.5 bg-purple-500 rounded-xl">
              <div className="bg-surface rounded-lg p-0.5">
                <img
                  src="/Logo_siri.jpg"
                  alt="Sirivatana"
                  className="w-8 h-8 rounded-md object-cover"
                />
              </div>
              <span className="text-white font-semibold text-sm whitespace-nowrap">
                ศิริวัฒนาอินเตอร์พริ้นท์ จำกัด (มหาชน)
              </span>
            </div>
          </div>
        </header>

        {readOnlyOwner && (
          <div className="bg-amber-50 border-b border-amber-200 px-8 py-2.5 text-sm text-amber-800 flex items-center gap-2">
            <Eye size={16} />
            <span className="flex-1">
              คุณกำลังดูบทสนทนาของ <strong>{readOnlyOwner}</strong> — โหมดอ่านอย่างเดียว
            </span>
            {/* Fork is offered only when viewing via a share token (team-shared
                panel) and the chat isn't the user's own. */}
            {readOnlyToken && readOnlyOwner !== username && (
              <button
                onClick={handleForkInline}
                disabled={forkingInline}
                className="flex-shrink-0 inline-flex items-center gap-1.5 px-3 py-1 bg-gradient-to-r from-purple-500 to-purple-600 text-white rounded-lg text-xs font-medium hover:from-purple-600 hover:to-purple-700 transition-all shadow-sm disabled:opacity-60"
              >
                {forkingInline ? (
                  <Loader2 size={13} className="animate-spin" />
                ) : (
                  <ClipboardList size={13} />
                )}
                รับเป็นแชทของฉัน
              </button>
            )}
          </div>
        )}

        {/* Prominent full-width banner so it's obvious the company-manual
            "expert" mode is active. Doubles as the exit control. */}
        {chatMode === "company" && !readOnlyOwner && (
          <div className="bg-gradient-to-r from-amber-100 via-amber-50 to-amber-100 border-b-2 border-amber-300 px-8 py-2.5 flex items-center gap-2.5 text-amber-900 shadow-sm">
            <span className="text-lg">📘</span>
            <span className="flex-1 text-sm font-semibold">
              โหมดคู่มือบริษัท — ผู้เชี่ยวชาญเฉพาะเรื่องภายในบริษัทศิริวัฒนาฯ
            </span>
            <button
              onClick={() => setChatMode("normal")}
              className="flex-shrink-0 inline-flex items-center gap-1 px-3 py-1 bg-white/70 hover:bg-surface text-amber-800 rounded-lg text-xs font-medium border border-amber-300 transition-all"
              title="ปิดโหมดคู่มือบริษัท (ยังอยู่ในแชทเดิม)"
            >
              <X size={13} />
              ปิดโหมด
            </button>
          </div>
        )}

        <div
          ref={scrollRef}
          className="flex-1 overflow-y-auto bg-gradient-to-b from-app/30 to-surface"
        >
          <div className="max-w-4xl mx-auto px-8 py-8 space-y-6">
            {messages.length === 0 && (
              <div className="text-center text-faint mt-20">
                <img
                  src="/Logo_siri.jpg"
                  alt="Sirivatana"
                  className="mx-auto w-20 h-20 rounded-2xl object-cover mb-4 shadow-md"
                />
                {chatMode === "company" ? (
                  <>
                    <p className="text-base font-semibold text-amber-700">
                      ผู้เชี่ยวชาญเฉพาะเรื่องบริษัท
                    </p>
                    <p className="text-sm text-faint mt-1">
                      ใช้ถามเรื่องที่ลงลึกเกี่ยวกับบริษัทโดยเฉพาะ — ระเบียบ นโยบาย คู่มือ และข้อมูลภายใน
                    </p>
                  </>
                ) : (
                  <>
                    <p>พิมพ์คำถามเกี่ยวกับบริษัทหรือคำถามทั่วไปได้เลย</p>
                    {HELP_PANEL_ENABLED && (
                      <button
                        onClick={() => setShowHelp(true)}
                        className="mt-3 inline-flex items-center gap-1.5 text-sm text-purple-600 hover:underline"
                      >
                        <Lightbulb size={15} />
                        ดูว่า SiriGPT ทำอะไรได้บ้าง
                      </button>
                    )}
                  </>
                )}
              </div>
            )}
            {messages.map((m, i) => {
              const isTyping = i === typingIndex;
              const isStreaming = !!m.streaming;
              const animating = isTyping || isStreaming;
              // a translation started from the chat: its job markers become cards
              const tj = m.role === "bot" ? translateJobs(m.text) : { ids: [], text: m.text };
              const shownText = isTyping ? tj.text.slice(0, typedChars) : tj.text;

              if (m.role === "user") {
                return (
                  <div key={i} className="flex justify-end">
                    <div className="max-w-2xl px-6 py-4 rounded-2xl shadow-md whitespace-pre-wrap bg-gradient-to-r from-purple-400 to-purple-500 text-white">
                      {m.attachments && m.attachments.length > 0 && (
                        <AttachmentList attachments={m.attachments} onUserBubble={true} />
                      )}
                      {m.text && <p className="leading-relaxed">{m.text}</p>}
                    </div>
                  </div>
                );
              }

              return (
                <div key={i} className="flex justify-start gap-3">
                  <img
                    src="/Logo_siri.jpg"
                    alt="Sirivatana"
                    className="w-9 h-9 rounded-full object-cover flex-shrink-0 shadow-sm border border-line"
                  />
                  <div className="flex-1 min-w-0 pt-1">
                    {m.attachments && m.attachments.length > 0 && isImageSource(m.source) && (
                      <AttachmentList attachments={m.attachments} onUserBubble={false} large />
                    )}
                    {isStreaming && m.generatingImage ? (
                      // Image generation is running (10-20s) — ChatGPT-style
                      // "creating image" placeholder with a shimmering canvas.
                      <div className="w-72 sm:w-80">
                        <div className="relative w-full aspect-square rounded-xl bg-gradient-to-br from-app to-surface3 border border-line overflow-hidden">
                          <div className="absolute inset-0 -translate-x-full animate-[shimmer_1.6s_infinite] bg-gradient-to-r from-transparent via-white/60 to-transparent" />
                          <div className="absolute inset-0 flex flex-col items-center justify-center gap-2">
                            <ImageIcon size={30} className="text-purple-300" />
                            <span className="text-sm text-muted">🎨 กำลังสร้างรูป…</span>
                            <span className="text-xs text-faint">อาจใช้เวลาสักครู่</span>
                          </div>
                        </div>
                      </div>
                    ) : isStreaming && !m.text ? (
                      // Streaming but no token yet — show a "thinking" indicator
                      // (classifier + RAG + first token take ~1-2s).
                      <div className="flex items-center gap-1.5 py-1">
                        <span
                          className="w-2 h-2 bg-purple-400 rounded-full animate-bounce"
                          style={{ animationDelay: "0ms" }}
                        />
                        <span
                          className="w-2 h-2 bg-purple-400 rounded-full animate-bounce"
                          style={{ animationDelay: "150ms" }}
                        />
                        <span
                          className="w-2 h-2 bg-purple-400 rounded-full animate-bounce"
                          style={{ animationDelay: "300ms" }}
                        />
                        <span className="ml-2 text-sm text-muted">{m.agentStatus ?? "กำลังคิด…"}</span>
                      </div>
                    ) : isTyping ? (
                      // Fake char-by-char typing (used by the file/non-stream
                      // path): render plain since slicing markdown mid-token
                      // would look broken.
                      <p className="leading-relaxed text-content whitespace-pre-wrap text-[15px]">
                        {shownText}
                        <span className="inline-block w-0.5 h-4 bg-purple-500 ml-0.5 align-middle animate-pulse" />
                      </p>
                    ) : (
                      // Real streaming + finished answers: render Markdown live
                      // so tables/bold/headings look formatted as they stream in
                      // (instead of raw "| col | col |" text).
                      (m.text || isStreaming) && <MarkdownMessage text={shownText} />
                    )}
                    {!animating && tj.ids.map((id) => <TranslationCard key={id} jobId={id} />)}
                    {/* Code Interpreter output (charts, Excel/CSV) follows the
                        answer that explains it. */}
                    {m.attachments && m.attachments.length > 0 && !isImageSource(m.source) && !animating && (
                      <div className="mt-3">
                        <AttachmentList attachments={m.attachments} onUserBubble={false} large />
                      </div>
                    )}
                    {/* Export controls — only when the bot's reply is an
                        export offer (user asked "ขอ PDF" etc.). Buttons act
                        on the most recent prior bot answer (the actual
                        content the user wants saved). */}
                    {m.text && !animating && m.source === "export_offer" && (
                      <ExportOfferActions
                        targetMessage={findPriorBotMessage(messages, i)}
                        targetQuestion={findPriorUserQuestion(messages, i)}
                        format={requestedExportFormat(m.question) ?? "pdf"}
                        onAlert={(msg) => setAlertMsg(msg)}
                      />
                    )}
                    {/* Copy + 👍/👎 on real answers (not export offers / blocked
                        replies / while typing). Feedback needs the saved row id
                        and is hidden in read-only views. */}
                    {m.text &&
                      !animating &&
                      m.source !== "export_offer" &&
                      m.source !== "blocked" && (
                        <div className="mt-2 flex items-center gap-1">
                          <button
                            onClick={() => copyAnswer(i, m.text)}
                            className="flex items-center gap-1 px-2 py-1 rounded-md text-xs text-faint hover:text-content2 hover:bg-surface3 transition-all"
                            title="คัดลอกคำตอบ"
                          >
                            {copiedMsgIdx === i ? (
                              <>
                                <Check size={13} className="text-green-600" />
                                <span className="text-green-600">คัดลอกแล้ว</span>
                              </>
                            ) : (
                              <Copy size={13} />
                            )}
                          </button>
                          {/* Export buttons appear only when the user's request
                              asked for that format (e.g. "...เป็น pdf"), so the
                              row stays clean otherwise. Excel also shows whenever
                              the answer has a table (handy + the user liked it). */}
                          {requestedExportFormat(m.question) === "pdf" && (
                            <button
                              onClick={() => exportPdf(m)}
                              className="flex items-center gap-1 px-2 py-1 rounded-md text-xs text-red-600 bg-red-50 hover:bg-red-100 transition-all"
                              title="ดาวน์โหลดคำตอบเป็น PDF"
                            >
                              <FileDown size={13} />
                              <span>ดาวน์โหลด PDF</span>
                            </button>
                          )}
                          {requestedExportFormat(m.question) === "docx" && (
                            <button
                              onClick={() => exportDocx(m.text)}
                              className="flex items-center gap-1 px-2 py-1 rounded-md text-xs text-blue-600 bg-blue-50 hover:bg-blue-100 transition-all"
                              title="ดาวน์โหลดคำตอบเป็น Word (.docx)"
                            >
                              <FileText size={13} />
                              <span>ดาวน์โหลด Word</span>
                            </button>
                          )}
                          {(requestedExportFormat(m.question) === "xlsx" ||
                            hasMarkdownTable(m.text)) && (
                            <button
                              onClick={() => exportXlsx(m.text)}
                              className="flex items-center gap-1 px-2 py-1 rounded-md text-xs text-green-700 bg-green-50 hover:bg-green-100 transition-all"
                              title="ดาวน์โหลดตารางเป็น Excel (.xlsx)"
                            >
                              <Sheet size={13} />
                              <span>ดาวน์โหลด Excel</span>
                            </button>
                          )}
                          {m.id && !readOnlyOwner && (
                            <>
                              <span className="w-px h-3.5 bg-line mx-0.5" />
                              <button
                                onClick={() => onThumb(i, m.id!, "up")}
                                className={`p-1 rounded-md transition-all ${
                                  m.myVote === "up"
                                    ? "text-green-600 bg-green-50"
                                    : "text-faint hover:text-content2 hover:bg-surface3"
                                }`}
                                title="คำตอบนี้มีประโยชน์"
                              >
                                <ThumbsUp size={13} />
                              </button>
                              <button
                                onClick={() => onThumb(i, m.id!, "down")}
                                className={`p-1 rounded-md transition-all ${
                                  m.myVote === "down"
                                    ? "text-red-600 bg-red-50"
                                    : "text-faint hover:text-content2 hover:bg-surface3"
                                }`}
                                title="คำตอบนี้ยังไม่ดี — ส่งให้แอดมินปรับปรุง"
                              >
                                <ThumbsDown size={13} />
                              </button>
                            </>
                          )}
                        </div>
                      )}
                  </div>
                </div>
              );
            })}
            {sending && !messages.some((mm) => mm.streaming) && (
              <div className="flex justify-start gap-3">
                <img
                  src="/Logo_siri.jpg"
                  alt="Sirivatana"
                  className="w-9 h-9 rounded-full object-cover flex-shrink-0 shadow-sm border border-line"
                />
                <div className="flex items-center gap-1.5 pt-3">
                  <span
                    className="w-2 h-2 bg-purple-400 rounded-full animate-bounce"
                    style={{ animationDelay: "0ms" }}
                  />
                  <span
                    className="w-2 h-2 bg-purple-400 rounded-full animate-bounce"
                    style={{ animationDelay: "150ms" }}
                  />
                  <span
                    className="w-2 h-2 bg-purple-400 rounded-full animate-bounce"
                    style={{ animationDelay: "300ms" }}
                  />
                  <span className="ml-2 text-sm text-muted">
                    {isProofreading(messages[messages.length - 1])
                      ? "กำลังตรวจคำผิดอย่างละเอียด (อาจใช้เวลา 1–2 นาที)…"
                      : hasSpreadsheet(messages[messages.length - 1])
                        ? "กำลังอ่านและจัดการไฟล์ (อาจใช้เวลา 1–2 นาที)…"
                        : "กำลังคิด…"}
                  </span>
                </div>
              </div>
            )}
          </div>
        </div>

        <div className="bg-surface border-t border-line px-8 py-6 shadow-lg">
          <form onSubmit={send} className="max-w-4xl mx-auto">
            {pendingFiles.length > 0 && (
              <div className="flex flex-wrap gap-2 mb-3">
                {pendingFiles.map((f, i) => (
                  <PendingFileChip
                    key={i}
                    file={f}
                    onRemove={() => removePendingFile(i)}
                  />
                ))}
              </div>
            )}
            <div className="flex gap-3 items-end">
              <input
                ref={fileInputRef}
                type="file"
                multiple
                accept={FILE_ACCEPT_ATTR}
                onChange={handleFilePick}
                className="hidden"
              />
              <button
                type="button"
                onClick={() => fileInputRef.current?.click()}
                disabled={
                  sending ||
                  !!readOnlyOwner ||
                  pendingFiles.length >= 5 ||
                  turnCount >= turnLimit
                }
                className="flex-shrink-0 p-3 bg-surface2 border border-line rounded-2xl hover:bg-surface3 transition-all text-muted disabled:opacity-50 disabled:cursor-not-allowed"
                title="แนบไฟล์ (รูป, PDF, Word, Excel, PowerPoint, ไฟล์เสียง, Text/Code — สูงสุด 5 ไฟล์)"
              >
                <Paperclip size={20} />
              </button>
              {MIC_ENABLED && micSupported && (
                <button
                  type="button"
                  onClick={toggleRecording}
                  disabled={sending || !!readOnlyOwner || transcribing || turnCount >= turnLimit}
                  className={`flex-shrink-0 p-3 rounded-2xl border transition-all disabled:opacity-50 disabled:cursor-not-allowed ${
                    isRecording
                      ? "bg-red-500 border-red-500 text-white animate-pulse"
                      : "bg-surface2 border-line hover:bg-surface3 text-muted"
                  }`}
                  title={isRecording ? "กำลังอัด — กดเพื่อหยุดและถอดเสียง" : "พูดถาม (อัดเสียง)"}
                >
                  {transcribing ? (
                    <Loader2 size={20} className="animate-spin" />
                  ) : isRecording ? (
                    <Square size={20} fill="currentColor" />
                  ) : (
                    <Mic size={20} />
                  )}
                </button>
              )}
              <textarea
                ref={inputRef}
                value={input}
                onChange={(e) => setInput(e.target.value)}
                onKeyDown={handleInputKeyDown}
                onPaste={handlePaste}
                rows={1}
                placeholder={
                  readOnlyOwner
                    ? "ไม่สามารถส่งข้อความในโหมดอ่านได้"
                    : turnCount >= turnLimit
                    ? `แชทนี้ครบ ${turnLimit} คำถามแล้ว — เปิดแชทใหม่เพื่อถามต่อ`
                    : pendingFiles.length > 0
                    ? "เขียนคำถามเกี่ยวกับไฟล์"
                    : "พิมพ์คำถาม…"
                }
                // Note: NOT disabled while sending. The send button below
                // turns into a "หยุด" button, so the user can keep typing
                // their next question while the bot is still answering —
                // ChatGPT-style. Submit handler guards against double-send.
                disabled={!!readOnlyOwner || turnCount >= turnLimit}
                className="flex-1 px-6 py-4 bg-surface2 border border-line rounded-2xl focus:outline-none focus:ring-2 focus:ring-purple-500 focus:border-transparent transition-all disabled:opacity-60 disabled:cursor-not-allowed resize-none overflow-y-auto leading-6"
              />
              {sending ? (
                <button
                  type="button"
                  onClick={cancelSend}
                  className="flex-shrink-0 px-8 py-4 bg-red-500 hover:bg-red-600 text-white rounded-2xl transition-all shadow-md hover:shadow-lg flex items-center gap-2"
                  title="หยุด AI"
                >
                  <Square size={18} fill="currentColor" />
                  <span>หยุด</span>
                </button>
              ) : (
                <button
                  type="submit"
                  disabled={
                    !!readOnlyOwner ||
                    (!input.trim() && pendingFiles.length === 0) ||
                    turnCount >= turnLimit
                  }
                  className="flex-shrink-0 px-8 py-4 bg-gradient-to-r from-purple-400 to-purple-500 text-white rounded-2xl hover:from-purple-500 hover:to-purple-600 transition-all shadow-md hover:shadow-lg transform hover:-translate-y-0.5 flex items-center gap-2 disabled:opacity-60 disabled:transform-none disabled:cursor-not-allowed"
                >
                  <Send size={20} />
                  <span>ส่ง</span>
                </button>
              )}
            </div>
            <p className="mt-2 text-xs text-faint text-center">
              กด{" "}
              <kbd className="px-1.5 py-0.5 bg-surface3 rounded text-muted font-mono text-[10px]">
                Enter
              </kbd>{" "}
              ส่ง • กด{" "}
              <kbd className="px-1.5 py-0.5 bg-surface3 rounded text-muted font-mono text-[10px]">
                Shift+Enter
              </kbd>{" "}
              ขึ้นบรรทัดใหม่
            </p>
          </form>
        </div>
      </main>

      <PromptModal
        open={!!renameTarget}
        onClose={() => setRenameTarget(null)}
        onConfirm={(newTitle) => {
          if (renameTarget) performRename(renameTarget.id, newTitle);
        }}
        title="เปลี่ยนชื่อบทสนทนา"
        description="ตั้งชื่อใหม่เพื่อหาง่ายขึ้นในประวัติ"
        initialValue={renameTarget?.title ?? ""}
        placeholder="ชื่อบทสนทนา"
        confirmLabel="บันทึก"
      />

      <PromptModal
        open={reasonTarget !== null}
        onClose={() => setReasonTarget(null)}
        onConfirm={(reason) => {
          if (reasonTarget && reason.trim()) {
            castVote(reasonTarget.index, reasonTarget.messageId, "down", reason.trim());
          }
          setReasonTarget(null);
        }}
        title="คำตอบนี้ยังไม่ดีตรงไหน?"
        description="บอกสั้นๆ ได้ (ไม่บังคับ) — ช่วยให้แอดมินปรับปรุงคำตอบได้ตรงจุด"
        initialValue=""
        placeholder="เช่น ข้อมูลไม่ตรง / ตอบไม่ครบ / ผิดประเด็น"
        confirmLabel="ส่ง"
      />

      <ConfirmModal
        open={deleteTargetId !== null}
        onClose={() => setDeleteTargetId(null)}
        onConfirm={() => {
          if (deleteTargetId !== null) performDelete(deleteTargetId);
        }}
        title="ลบบทสนทนานี้?"
        description="ข้อความทั้งหมดในบทสนทนานี้จะหายไปและไม่สามารถกู้คืนได้"
        confirmLabel="ลบ"
        danger
      />

      <ConfirmModal
        open={adminDeleteTarget !== null}
        onClose={() => setAdminDeleteTarget(null)}
        onConfirm={() => {
          if (adminDeleteTarget) performAdminDelete(adminDeleteTarget.sid);
        }}
        title="ลบบทสนทนาของทีม?"
        description={
          adminDeleteTarget
            ? `Admin action: คุณกำลังจะลบบทสนทนา "${adminDeleteTarget.title}" ของ ${adminDeleteTarget.owner} — การลบนี้ถาวร ไม่สามารถกู้คืนได้ และจะถูกบันทึกใน audit log`
            : ""
        }
        confirmLabel="ลบ"
        danger
      />

      <AlertModal
        open={!!alertMsg}
        onClose={() => setAlertMsg(null)}
        title="เกิดข้อผิดพลาด"
        description={alertMsg ?? ""}
        variant="error"
      />

      <MemoryModal open={showMemory} onClose={() => setShowMemory(false)} />

      <CapabilitiesModal
        open={showHelp}
        onClose={() => setShowHelp(false)}
        onPick={(prompt) => {
          setInput(prompt);
          setShowHelp(false);
          inputRef.current?.focus();
        }}
      />

      <ShareModal
        open={shareOpen}
        busy={shareBusy}
        isAdmin={role === "admin"}
        users={shareUsers}
        selected={shareSel}
        sharedToken={sharedToken}
        onToggleUser={(id) =>
          setShareSel((prev) => {
            const next = new Set(prev);
            if (next.has(id)) next.delete(id);
            else next.add(id);
            return next;
          })
        }
        onSave={saveShare}
        onUnshare={unshareCurrent}
        onClose={() => setShareOpen(false)}
      />
    </div>
  );
}

export function ShareModal({
  open,
  busy,
  isAdmin,
  users,
  selected,
  sharedToken,
  onToggleUser,
  onSave,
  onUnshare,
  onClose,
}: {
  open: boolean;
  busy: boolean;
  isAdmin: boolean;
  users: ShareUser[];
  selected: Set<number>;
  sharedToken: string | null;
  onToggleUser: (id: number) => void;
  onSave: () => void;
  onUnshare: () => void;
  onClose: () => void;
}) {
  const [q, setQ] = useState("");
  const [copied, setCopied] = useState(false);
  const [copyHint, setCopyHint] = useState(false);
  const urlRef = useRef<HTMLInputElement>(null);
  if (!open) return null;
  const url =
    typeof window !== "undefined" && sharedToken
      ? `${window.location.origin}/chat/shared/${sharedToken}`
      : "";
  async function copyUrl() {
    if (!url) return;
    let ok = false;
    if (typeof navigator !== "undefined" && navigator.clipboard && window.isSecureContext) {
      try {
        await navigator.clipboard.writeText(url);
        ok = true;
      } catch {
        ok = false;
      }
    }
    if (!ok && urlRef.current) {
      urlRef.current.focus();
      urlRef.current.select();
      urlRef.current.setSelectionRange(0, url.length);
      try {
        ok = document.execCommand("copy");
      } catch {
        ok = false;
      }
    }
    if (ok) {
      setCopied(true);
      setCopyHint(false);
      setTimeout(() => setCopied(false), 1800);
    } else {
      urlRef.current?.focus();
      urlRef.current?.select();
      setCopyHint(true);
    }
  }
  const filtered = users.filter((u) =>
    u.username.toLowerCase().includes(q.toLowerCase()),
  );

  const linkBlock = sharedToken ? (
    <div className="mt-4 pt-4 border-t border-line">
      <p className="text-xs font-medium text-muted mb-2">
        🔗 ลิงก์สำหรับส่งให้ผู้รับ
        <span className="font-normal text-faint">
          {isAdmin && selected.size > 0
            ? " — เฉพาะคนที่เลือกไว้เท่านั้นที่เปิดได้"
            : " — ใครมีลิงก์นี้ + login ก็เปิดได้"}
        </span>
      </p>
      <div className="flex items-center gap-2">
        <input
          ref={urlRef}
          type="text"
          readOnly
          value={url}
          onFocus={(e) => e.target.select()}
          className="flex-1 px-3 py-2 text-xs border border-line rounded-lg bg-surface2 text-muted"
        />
        <button
          onClick={copyUrl}
          className="px-3 py-2 text-sm rounded-lg bg-gray-800 text-white hover:bg-gray-700 flex items-center gap-1 shrink-0"
        >
          {copied ? <Check size={14} /> : <Copy size={14} />}
          {copied ? "คัดลอกแล้ว" : "คัดลอก"}
        </button>
      </div>
      {copyHint && (
        <p className="mt-1.5 text-xs text-amber-600">
          เลือกข้อความให้แล้ว — กด <strong>Ctrl+C</strong> เพื่อคัดลอก
        </p>
      )}
      <button
        onClick={onUnshare}
        disabled={busy}
        className="mt-3 text-xs text-rose-500 hover:underline disabled:opacity-50"
      >
        ยกเลิกการแชร์ (แชทยังอยู่ของคุณ)
      </button>
    </div>
  ) : null;

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center bg-black/40 backdrop-blur-sm p-4"
      onClick={onClose}
    >
      <div
        className="w-full max-w-md bg-surface rounded-2xl shadow-2xl border border-line p-6"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="flex items-center justify-between mb-1">
          <h3 className="text-lg font-semibold text-content flex items-center gap-2">
            <Share2 size={18} className="text-purple-600" />
            แชร์แชทให้เพื่อนร่วมทีม
          </h3>
          <button
            onClick={onClose}
            className="text-faint hover:text-muted"
            aria-label="close"
          >
            <X size={20} />
          </button>
        </div>

        {isAdmin ? (
          <>
            <p className="text-sm text-muted mb-3">
              เลือกคนที่จะให้เห็นแชทนี้ — เฉพาะคนที่เลือกเท่านั้นที่เห็นในกล่อง
              &quot;แชร์ร่วมกันในทีม&quot;. ถ้าไม่เลือกใคร = ลิงก์เปิดได้ทุกคนที่ login
            </p>
            <input
              value={q}
              onChange={(e) => setQ(e.target.value)}
              placeholder="ค้นหาชื่อ..."
              className="w-full mb-3 px-3 py-2 text-sm border border-line rounded-lg focus:outline-none focus:border-purple-400"
            />
            <div className="max-h-56 overflow-y-auto border border-line rounded-lg divide-y divide-line">
              {busy && users.length === 0 ? (
                <div className="p-4 text-center text-sm text-faint">
                  <Loader2 className="inline animate-spin" size={16} /> กำลังโหลด...
                </div>
              ) : filtered.length === 0 ? (
                <div className="p-4 text-center text-sm text-faint">ไม่พบผู้ใช้</div>
              ) : (
                filtered.map((u) => (
                  <label
                    key={u.id}
                    className="flex items-center gap-3 px-3 py-2 hover:bg-surface2 cursor-pointer"
                  >
                    <input
                      type="checkbox"
                      checked={selected.has(u.id)}
                      onChange={() => onToggleUser(u.id)}
                      className="accent-purple-600"
                    />
                    <span className="text-sm text-content2">{u.username}</span>
                  </label>
                ))
              )}
            </div>
            <div className="mt-4 flex items-center justify-between">
              <span className="text-xs text-muted">เลือกแล้ว {selected.size} คน</span>
              <div className="flex gap-2">
                <button
                  onClick={onClose}
                  className="px-4 py-2 text-sm text-muted rounded-lg hover:bg-surface3"
                >
                  ปิด
                </button>
                <button
                  onClick={onSave}
                  disabled={busy}
                  className="px-4 py-2 text-sm font-medium text-white bg-purple-600 rounded-lg hover:bg-purple-700 disabled:opacity-50 flex items-center gap-1"
                >
                  {busy && <Loader2 size={14} className="animate-spin" />}
                  บันทึก
                </button>
              </div>
            </div>
            {linkBlock}
          </>
        ) : (
          <>
            <p className="text-sm text-muted mb-1">
              คัดลอกลิงก์ส่งให้เพื่อน — เปิดดูแบบอ่านอย่างเดียว และรับเป็นแชทตัวเองได้
            </p>
            {busy && !sharedToken ? (
              <div className="py-6 text-center text-sm text-faint">
                <Loader2 className="inline animate-spin" size={16} /> กำลังสร้างลิงก์...
              </div>
            ) : (
              linkBlock
            )}
          </>
        )}
      </div>
    </div>
  );
}

export function TurnCounter({
  count,
  limit,
  onNewChat,
}: {
  count: number;
  limit: number;
  onNewChat: () => void;
}) {
  const remaining = Math.max(0, limit - count);
  const atLimit = count >= limit;
  const nearLimit = !atLimit && remaining <= 5;

  let style = "bg-surface3 text-muted border-line";
  if (atLimit) style = "bg-red-100 text-red-700 border-red-300";
  else if (nearLimit) style = "bg-amber-100 text-amber-800 border-amber-300";

  return (
    <div
      className={`flex items-center gap-2 px-3 py-1.5 rounded-lg border text-xs ${style}`}
      title={
        atLimit
          ? "แชทนี้ครบจำนวนคำถามแล้ว — เปิดแชทใหม่เพื่อถามต่อ"
          : `ใช้ไป ${count} / ${limit} คำถามต่อแชท`
      }
    >
      <span className="font-medium">{count}/{limit}</span>
      {nearLimit && <span className="hidden sm:inline">เหลือ {remaining}</span>}
      {atLimit && (
        <button
          type="button"
          onClick={onNewChat}
          className="ml-1 px-2 py-0.5 rounded bg-surface border border-red-300 text-red-700 hover:bg-red-50 transition-all font-medium"
        >
          + แชทใหม่
        </button>
      )}
    </div>
  );
}

export function findPriorBotMessage(messages: Msg[], offerIdx: number): Msg | null {
  // Walk backwards from the export-offer message to find the most recent
  // bot answer — that's the content the user wants saved.
  for (let i = offerIdx - 1; i >= 0; i--) {
    const m = messages[i];
    if (m.role === "bot" && m.source !== "export_offer" && m.source !== "blocked") {
      return m;
    }
  }
  return null;
}

export function findPriorUserQuestion(messages: Msg[], offerIdx: number): string | undefined {
  // The user question that produced the prior bot answer — used as PDF title.
  // Walk back: offer (bot) → request (user) → answer (bot) → real question (user).
  const priorBot = findPriorBotMessage(messages, offerIdx);
  if (!priorBot) return undefined;
  const botIdx = messages.indexOf(priorBot);
  for (let i = botIdx - 1; i >= 0; i--) {
    if (messages[i].role === "user") return messages[i].text;
  }
  return undefined;
}

export function ExportOfferActions({
  targetMessage,
  targetQuestion,
  format = "pdf",
  onAlert,
}: {
  targetMessage: Msg | null;
  targetQuestion?: string;
  format?: "pdf" | "docx" | "xlsx";
  onAlert: (msg: string) => void;
}) {
  const [exporting, setExporting] = useState(false);
  const [downloading, setDownloading] = useState(false);

  if (!targetMessage) {
    return (
      <p className="mt-2 text-xs text-muted italic">
        ยังไม่มีคำตอบล่าสุดให้บันทึก — ลองถามคำถามก่อน แล้วพิมพ์ "ขอ PDF" อีกครั้งค่ะ
      </p>
    );
  }

  const hasSource =
    !!targetMessage.source_knowledge_id && !!targetMessage.source_file;

  const fmtMeta = {
    pdf: { label: "PDF", verb: "สร้าง PDF" },
    docx: { label: "Word", verb: "สร้าง Word" },
    xlsx: { label: "Excel", verb: "สร้าง Excel" },
  }[format];

  async function handleExport() {
    if (exporting || !targetMessage) return;
    setExporting(true);
    try {
      const titleBase = targetQuestion?.trim() || "Sirivatana chat";
      const safeTitle =
        titleBase.length > 60 ? titleBase.slice(0, 57) + "..." : titleBase;
      if (format === "docx") {
        await exportAnswerDocx({
          content: targetMessage.text,
          title: safeTitle,
          filename: `Sirivatana_${sanitizeFilename(safeTitle)}.docx`,
        });
      } else if (format === "xlsx") {
        await exportAnswerXlsx({
          content: targetMessage.text,
          title: safeTitle,
          filename: `Sirivatana_${sanitizeFilename(safeTitle)}.xlsx`,
        });
      } else {
        await exportAnswerPdf({
          content: targetMessage.text,
          title: safeTitle,
          userQuestion: targetQuestion,
          filename: `Sirivatana_${sanitizeFilename(safeTitle)}.pdf`,
        });
      }
    } catch (e: unknown) {
      onAlert(
        `Export ${fmtMeta.label} ไม่สำเร็จ: ` +
          (e instanceof Error ? e.message : ""),
      );
    } finally {
      setExporting(false);
    }
  }

  async function handleDownloadSource() {
    if (!targetMessage?.source_knowledge_id || downloading) return;
    setDownloading(true);
    try {
      await downloadSourceFile(targetMessage.source_knowledge_id);
    } catch (e: unknown) {
      onAlert(
        "ดาวน์โหลดเอกสารต้นฉบับไม่สำเร็จ: " +
          (e instanceof Error ? e.message : ""),
      );
    } finally {
      setDownloading(false);
    }
  }

  return (
    <div className="mt-3 flex flex-wrap items-center gap-2">
      <button
        type="button"
        onClick={handleExport}
        disabled={exporting}
        className="inline-flex items-center gap-1.5 px-4 py-2 text-sm rounded-xl border border-purple-300 bg-app text-purple-700 hover:bg-purple-100 hover:border-purple-400 transition-all disabled:opacity-60 disabled:cursor-wait shadow-sm"
        title={`บันทึกคำตอบล่าสุดเป็น ${fmtMeta.label}`}
      >
        {exporting ? (
          <>
            <Loader2 size={15} className="animate-spin" />
            กำลัง{fmtMeta.verb}…
          </>
        ) : (
          <>
            <FileDown size={15} />
            ดาวน์โหลด {fmtMeta.label}
          </>
        )}
      </button>

      {hasSource && (
        <button
          type="button"
          onClick={handleDownloadSource}
          disabled={downloading}
          className="inline-flex items-center gap-1.5 px-4 py-2 text-sm rounded-xl border border-line bg-surface text-content2 hover:bg-surface2 hover:border-line transition-all disabled:opacity-60 disabled:cursor-wait shadow-sm max-w-[360px]"
          title={`ดาวน์โหลด: ${targetMessage.source_file}`}
        >
          {downloading ? (
            <>
              <Loader2 size={15} className="animate-spin" />
              กำลังดาวน์โหลด…
            </>
          ) : (
            <>
              <FileText size={15} className="flex-shrink-0 text-purple-500" />
              <span className="truncate">📎 {targetMessage.source_file}</span>
            </>
          )}
        </button>
      )}
    </div>
  );
}

export function sanitizeFilename(name: string): string {
  // Strip characters Windows / OSX can't have in a filename, plus any whitespace
  // that survives. Keep Thai chars intact so the file name stays meaningful.
  return name.replace(/[\\/:*?"<>|]+/g, "").replace(/\s+/g, "_").slice(0, 80) || "chat";
}

function PendingFileChip({ file, onRemove }: { file: File; onRemove: () => void }) {
  const isImage = file.type.startsWith("image/");
  const [thumb, setThumb] = useState<string | null>(null);

  useEffect(() => {
    if (!isImage) return;
    const url = URL.createObjectURL(file);
    setThumb(url);
    return () => URL.revokeObjectURL(url);
  }, [file, isImage]);

  return (
    <div className="flex items-center gap-2 bg-app border border-purple-200 rounded-xl px-3 py-2 text-sm">
      {isImage && thumb ? (
        <img
          src={thumb}
          alt={file.name}
          className="w-10 h-10 rounded-md object-cover flex-shrink-0"
        />
      ) : (
        <div className="w-10 h-10 rounded-md bg-purple-100 flex items-center justify-center text-purple-600 flex-shrink-0">
          <FileText size={20} />
        </div>
      )}
      <div className="min-w-0">
        <p className="text-content truncate max-w-[140px]">{file.name}</p>
        <p className="text-xs text-muted">{(file.size / 1024).toFixed(0)} KB</p>
      </div>
      <button
        type="button"
        onClick={onRemove}
        className="text-faint hover:text-red-500 ml-1"
      >
        <X size={16} />
      </button>
    </div>
  );
}

function AttachmentList({
  attachments,
  onUserBubble,
  large = false,
}: {
  attachments: Attachment[];
  onUserBubble: boolean;
  // `large` = AI-generated image → show a big preview instead of a thumbnail.
  large?: boolean;
}) {
  return (
    <div className={`flex flex-wrap gap-2 ${onUserBubble ? "mb-2" : ""}`}>
      {attachments.map((a) =>
        a.content_type.startsWith("image/") ? (
          <AttachmentImage
            key={a.id}
            attachment={a}
            onUserBubble={onUserBubble}
            large={large}
          />
        ) : (
          <AttachmentFile key={a.id} attachment={a} onUserBubble={onUserBubble} />
        ),
      )}
    </div>
  );
}

export function AttachmentImage({
  attachment,
  onUserBubble,
  large = false,
}: {
  attachment: Attachment;
  onUserBubble: boolean;
  large?: boolean;
}) {
  const [url, setUrl] = useState<string | null>(attachment.previewUrl ?? null);
  const [zoomed, setZoomed] = useState(false);

  useEffect(() => {
    // Optimistic upload: render the local blob preview, nothing to fetch.
    if (attachment.previewUrl) {
      setUrl(attachment.previewUrl);
      return;
    }
    if (attachment.id < 0) return; // optimistic, no URL yet
    let cancelled = false;
    fetchAttachmentBlobUrl(attachment.id).then((u) => {
      if (!cancelled) setUrl(u);
    });
    return () => {
      cancelled = true;
      if (url) URL.revokeObjectURL(url);
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [attachment.id, attachment.previewUrl]);

  // While the lightbox is open: close on ESC and lock background scroll.
  useEffect(() => {
    if (!zoomed) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") setZoomed(false);
    };
    window.addEventListener("keydown", onKey);
    document.body.style.overflow = "hidden";
    return () => {
      window.removeEventListener("keydown", onKey);
      document.body.style.overflow = "";
    };
  }, [zoomed]);

  if (!url) {
    return (
      <div
        className={`rounded-lg flex items-center justify-center ${
          large ? "w-72 h-72 sm:w-80 sm:h-80" : "w-32 h-32"
        } ${onUserBubble ? "bg-white/10" : "bg-surface3"}`}
      >
        <ImageIcon size={24} className={onUserBubble ? "text-white/60" : "text-faint"} />
      </div>
    );
  }

  // Generated images (large) show the full picture uncropped at a big size;
  // uploaded thumbnails stay small and cropped to keep the bubble compact.
  // Clicking opens an in-page lightbox (ChatGPT-style) instead of a new tab.
  return (
    <>
      <button
        type="button"
        onClick={() => setZoomed(true)}
        className="block cursor-zoom-in"
        title="กดเพื่อดูรูปเต็ม"
      >
        <img
          src={url}
          alt={attachment.filename}
          className={
            large
              ? "w-72 sm:w-80 h-auto rounded-xl object-contain border border-line shadow-sm hover:opacity-95 transition-opacity"
              : "w-32 h-32 rounded-lg object-cover border border-white/20 hover:opacity-90 transition-opacity"
          }
        />
      </button>

      {zoomed && (
        <div
          className="fixed inset-0 z-[100] bg-black/80 backdrop-blur-sm flex items-center justify-center p-4"
          onClick={() => setZoomed(false)}
        >
          {/* Controls (stop propagation so clicks here don't close) */}
          <div
            className="absolute top-4 right-4 flex items-center gap-2"
            onClick={(e) => e.stopPropagation()}
          >
            <a
              href={url}
              download={attachment.filename || "image.png"}
              className="w-10 h-10 flex items-center justify-center rounded-full bg-white/15 hover:bg-white/25 text-white transition-colors"
              title="ดาวน์โหลด"
            >
              <FileDown size={18} />
            </a>
            <button
              type="button"
              onClick={() => setZoomed(false)}
              className="w-10 h-10 flex items-center justify-center rounded-full bg-white/15 hover:bg-white/25 text-white transition-colors"
              title="ปิด (ESC)"
            >
              <X size={20} />
            </button>
          </div>

          <img
            src={url}
            alt={attachment.filename}
            className="max-w-[92vw] max-h-[90vh] object-contain rounded-lg shadow-2xl"
            onClick={(e) => e.stopPropagation()}
          />
        </div>
      )}
    </>
  );
}

function AttachmentFile({
  attachment,
  onUserBubble,
}: {
  attachment: Attachment;
  onUserBubble: boolean;
}) {
  const isSheet = SPREADSHEET_RE.test(attachment.filename);
  async function open() {
    if (attachment.id < 0) return;
    const u = await fetchAttachmentBlobUrl(attachment.id);
    // PDFs/plain text preview in a tab; anything else (Excel/CSV…) would
    // download under the blob's random name, so save it under its real name.
    const ct = attachment.content_type || "";
    if (ct === "application/pdf" || (ct.startsWith("text/") && !isSheet)) {
      window.open(u, "_blank");
      return;
    }
    const a = document.createElement("a");
    a.href = u;
    a.download = attachment.filename;
    document.body.appendChild(a);
    a.click();
    a.remove();
  }
  return (
    <button
      type="button"
      onClick={open}
      title={isSheet ? "ดาวน์โหลด" : undefined}
      className={`flex items-center gap-2 px-3 py-2 rounded-xl text-sm transition-all max-w-[260px] ${
        onUserBubble
          ? "bg-white/15 hover:bg-white/25 text-white"
          : "bg-surface2 hover:bg-surface3 text-content2 border border-line"
      }`}
    >
      <div
        className={`w-9 h-9 rounded-md flex items-center justify-center flex-shrink-0 ${
          onUserBubble
            ? "bg-white/20"
            : isSheet
              ? "bg-green-100 text-green-700"
              : "bg-purple-100 text-purple-600"
        }`}
      >
        {isSheet ? <Sheet size={18} /> : <FileText size={18} />}
      </div>
      <div className="min-w-0 text-left">
        <p className="truncate">{attachment.filename}</p>
        <p className={`text-xs ${onUserBubble ? "text-white/70" : "text-muted"}`}>
          {(attachment.size_bytes / 1024).toFixed(0)} KB
          {attachment.generated && " · กดเพื่อดาวน์โหลด"}
        </p>
      </div>
    </button>
  );
}
