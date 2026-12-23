"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

type Profile = { user_id: string; diet: string; allergens: string[]; city: string; budget: number | null; version: number; address_id: string | null };
type Cart = { version: number; items: Array<{ dish_id: string; name: string; quantity: number; unit_price: number; line_total: number; allergens: string[]; spice_level: number }>; total: number; eta_minutes: number | null; applied?: { diet: string; excluded_allergens: string[]; effective_limit: number | null } };
type EventMessage = { kind: string; data: Record<string, unknown> };
type ChatMessage = { role: "user" | "assistant"; text: string; events?: EventMessage[] };

const API = process.env.NEXT_PUBLIC_API_URL ?? "http://localhost:8000";

function csrf() {
  if (typeof document === "undefined") return "";
  return document.cookie.split("; ").find((part) => part.startsWith("twiggy_csrf="))?.split("=")[1] ?? "";
}

async function api(path: string, init: RequestInit = {}) {
  const headers = new Headers(init.headers);
  headers.set("Content-Type", "application/json");
  const token = csrf();
  if (token) headers.set("X-CSRF-Token", decodeURIComponent(token));
  const response = await fetch(`${API}${path}`, { ...init, headers, credentials: "include" });
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message ?? "Request failed");
  return body;
}

export default function Home() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [authMode, setAuthMode] = useState<"login" | "signup">("login");
  const [email, setEmail] = useState("");
  const [password, setPassword] = useState("");
  const [city, setCity] = useState("Bengaluru");
  const [diet, setDiet] = useState("veg");
  const [allergens, setAllergens] = useState("");
  const [authError, setAuthError] = useState("");
  const [threadId, setThreadId] = useState<string | null>(null);
  const [messages, setMessages] = useState<ChatMessage[]>([]);
  const [cart, setCart] = useState<Cart | null>(null);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [streamError, setStreamError] = useState("");
  const [approvalStage, setApprovalStage] = useState<"normal" | "high" | null>(null);
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null);
  const [profileOpen, setProfileOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  async function restore() {
    try {
      const current = await api("/api/profile");
      setProfile(current);
      const threads = await api("/api/genie/threads");
      const id = threads.items?.[0]?.thread_id ?? (await api("/api/genie/threads", { method: "POST", body: "{}" })).thread_id;
      setThreadId(id);
      const thread = await api(`/api/genie/threads/${id}`);
      setMessages(thread.messages.filter((message: ChatMessage) => message.role === "user" || message.role === "assistant"));
      setCart((await api("/api/cart")) as Cart);
    } catch { setProfile(null); }
  }

  useEffect(() => {
    const timer = window.setTimeout(() => { void restore(); }, 0);
    return () => window.clearTimeout(timer);
  }, []);

  async function authenticate(event: FormEvent) {
    event.preventDefault(); setAuthError("");
    try {
      if (authMode === "signup") {
        await api("/api/auth/signup", { method: "POST", body: JSON.stringify({ email, password, profile: { diet, allergens: allergens.split(",").map((value) => value.trim()).filter(Boolean), city } }) });
      } else await api("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) });
      await restore();
    } catch (error) { setAuthError(error instanceof Error ? error.message : "Authentication failed"); }
  }

  async function logout() {
    await api("/api/auth/logout", { method: "POST", body: "{}" }).catch(() => undefined);
    setProfile(null); setThreadId(null); setMessages([]); setCart(null);
  }

  function parseSse(buffer: string, onEvent: (event: EventMessage) => void) {
    for (const block of buffer.split("\n\n")) {
      const data = block.split("\n").find((line) => line.startsWith("data: "))?.slice(6);
      if (data) { try { const parsed = JSON.parse(data); onEvent({ kind: parsed.kind, data: parsed.data ?? {} }); } catch { /* partial chunk */ } }
    }
  }

  async function send(text = draft) {
    const value = text.trim();
    if (!value || !threadId || sending) return;
    setDraft(""); setSending(true); setStreamError("");
    setMessages((previous) => [...previous, { role: "user", text: value }]);
    const requestId = crypto.randomUUID();
    try {
      const response = await fetch(`${API}/api/genie/threads/${threadId}/turn`, { method: "POST", credentials: "include", headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf(), "X-Request-ID": requestId }, body: JSON.stringify({ text: value, request_id: requestId }) });
      if (!response.ok || !response.body) throw new Error("Genie stream could not start");
      const reader = response.body.getReader(); const decoder = new TextDecoder(); let pending = ""; const events: EventMessage[] = []; let assistantText = "";
      setMessages((previous) => [...previous, { role: "assistant", text: "", events }]);
      while (true) {
        const part = await reader.read(); if (part.done) break; pending += decoder.decode(part.value, { stream: true });
        const complete = pending.lastIndexOf("\n\n"); if (complete < 0) continue;
        const chunk = pending.slice(0, complete + 2); pending = pending.slice(complete + 2);
        parseSse(chunk, (event) => {
          events.push(event);
          if (event.kind === "assistant_text_delta") assistantText = String(event.data.text ?? "");
          if (event.kind === "cart_update") setCart(event.data as unknown as Cart);
          if (event.kind === "preview_ready") setPreview(event.data);
          if (event.kind === "approval_required" || event.kind === "high_value_approval_required") setApprovalStage(String(event.data.stage ?? "normal") as "normal" | "high");
          setMessages((previous) => previous.map((message, index) => index === previous.length - 1 ? { ...message, text: assistantText, events: [...events] } : message));
        });
      }
      setCart((await api("/api/cart")) as Cart);
    } catch (error) { setStreamError(error instanceof Error ? error.message : "The stream was interrupted. Retry safely."); }
    finally { setSending(false); inputRef.current?.focus(); }
  }

  async function approve(stage: "normal" | "high") {
    if (!threadId) return;
    try {
      const challenge = await api(`/api/genie/threads/${threadId}/approval/challenge`, { method: "POST", body: JSON.stringify({ stage }) });
      await api(`/api/genie/threads/${threadId}/approval`, { method: "POST", body: JSON.stringify({ stage, action_nonce: challenge.action_nonce }) });
      setApprovalStage(null); setMessages((previous) => [...previous, { role: "assistant", text: stage === "high" ? "High-value approval recorded. Send ‘yes’ to place the order." : "Approval recorded. Send ‘yes’ to place the order." }]);
    } catch (error) { setStreamError(error instanceof Error ? error.message : "Approval could not be recorded"); }
  }

  async function decline() {
    if (!threadId) return;
    await api(`/api/genie/threads/${threadId}/decline`, { method: "POST" }).catch((error) => setStreamError(error.message));
    setPreview(null); setApprovalStage(null); setMessages((previous) => [...previous, { role: "assistant", text: "Preview declined. Your cart is still editable." }]);
  }

  async function mutate(dishId: string, quantity: number) {
    if (!cart) return;
    try { setCart(await api("/api/cart/items", { method: "POST", body: JSON.stringify({ dish_id: dishId, quantity, operation: "set", expected_version: cart.version, request_id: crypto.randomUUID() }) })); } catch (error) { setStreamError(error instanceof Error ? error.message : "Cart changed; refresh and retry"); }
  }

  if (!profile) return <main className="auth-shell"><section className="auth-card" aria-labelledby="auth-title"><div className="brand-mark">✦</div><p className="eyebrow">TWIGGY GENIE</p><h1 id="auth-title">A calmer way to order.</h1><p className="muted">Your authenticated food concierge, with every safety check visible before checkout.</p><div className="segmented" role="tablist"><button className={authMode === "login" ? "active" : ""} onClick={() => setAuthMode("login")}>Log in</button><button className={authMode === "signup" ? "active" : ""} onClick={() => setAuthMode("signup")}>Create account</button></div><form onSubmit={authenticate} className="stacked-form"><label>Email<input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required /></label><label>Password<input type="password" minLength={10} value={password} onChange={(event) => setPassword(event.target.value)} required /></label>{authMode === "signup" && <><label>Delivery city<select value={city} onChange={(event) => setCity(event.target.value)}>{["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai"].map((value) => <option key={value}>{value}</option>)}</select></label><label>Diet<select value={diet} onChange={(event) => setDiet(event.target.value)}><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian</option></select></label><label>Allergens <span className="muted">comma-separated</span><input value={allergens} onChange={(event) => setAllergens(event.target.value)} placeholder="peanut, shellfish" /></label></>}{authError && <p className="error" role="alert">{authError}</p>}<button className="primary" type="submit">{authMode === "login" ? "Enter Genie" : "Start ordering"}</button></form><p className="fine-print">Your credentials stay in the secure Twiggy session. Genie never sees your browser token.</p></section></main>;

  return <main className="app-shell"><header className="topbar"><div className="brand"><span className="brand-mark small">✦</span><span>Twiggy <em>Genie</em></span></div><div className="top-actions"><span className="city-pill">● {profile.city}</span><button className="ghost" onClick={() => setProfileOpen(!profileOpen)} aria-expanded={profileOpen}>Profile</button><button className="ghost" onClick={logout}>Log out</button></div></header><div className="app-grid"><aside className="conversation-rail"><p className="eyebrow">YOUR GENIE</p><button className="new-thread" onClick={async () => { const created = await api("/api/genie/threads", { method: "POST", body: "{}" }); setThreadId(created.thread_id); setMessages([]); setPreview(null); }}>＋ New conversation</button><div className="rail-note">Ask naturally. Genie will show every catalogue lookup and wait for your approval before ordering.</div><div className="trust-list"><span>✓ Diet-aware</span><span>✓ Allergen-safe filtering</span><span>✓ Browser approval</span></div></aside><section className="chat-pane" aria-label="Genie conversation"><div className="chat-head"><div><p className="eyebrow">CONVERSATION</p><h1>What are we eating?</h1></div><span className={sending ? "status live" : "status"}>{sending ? "Genie is thinking" : "Ready"}</span></div><div className="messages" aria-live="polite">{messages.length === 0 && <div className="welcome"><div className="welcome-orb">✦</div><h2>Tell me what sounds good.</h2><p>I’ll search eligible dishes in {profile.city}, keep your {profile.diet} preference and allergens in view, and show you the exact cart before anything is placed.</p><div className="suggestions"><button onClick={() => void send("Something spicy under ₹400")}>Something spicy under ₹400</button><button onClick={() => void send("A light Jain lunch")}>A light Jain lunch</button><button onClick={() => void send("My usual")}>My usual</button></div></div>}{messages.map((message, index) => <div className={`message-row ${message.role}`} key={`${index}-${message.text}`}><div className={`message ${message.role}`}>{message.role === "assistant" && <span className="message-icon">✦</span>}<p>{message.text || (sending && index === messages.length - 1 ? "…" : "")}</p>{message.events?.some((event) => event.kind === "tool_call_start") && <details className="trace"><summary>View safe tool activity</summary>{message.events.filter((event) => event.kind === "tool_call_start").map((event, eventIndex) => <span key={eventIndex}>↳ {String(event.data.name)} <small>verified MCP tool</small></span>)}</details>}</div></div>)}</div>{streamError && <div className="error-bar" role="alert">{streamError} <button onClick={() => setStreamError("")}>Dismiss</button></div>}<form className="composer" onSubmit={(event) => { event.preventDefault(); void send(); }}><input ref={inputRef} value={draft} onChange={(event) => setDraft(event.target.value)} disabled={sending} placeholder="Ask Genie to find dinner…" aria-label="Message Genie" /><button className="send" disabled={sending || !draft.trim()} aria-label="Send message">↑</button></form></section><aside className="cart-panel" aria-label="Live cart"><div className="cart-title"><div><p className="eyebrow">LIVE CART</p><h2>Your order</h2></div><span className="cart-count">{cart?.items.length ?? 0}</span></div>{cart?.items.length ? <div className="cart-lines">{cart.items.map((item) => <div className="cart-line" key={item.dish_id}><div className="dish-dot" /><div className="line-info"><strong>{item.name}</strong><small>₹{item.unit_price} · spice {item.spice_level}/5</small><div className="qty"><button onClick={() => void mutate(item.dish_id, Math.max(1, item.quantity - 1))} aria-label={`Decrease ${item.name}`}>−</button><span>{item.quantity}</span><button onClick={() => void mutate(item.dish_id, item.quantity + 1)} aria-label={`Increase ${item.name}`}>＋</button></div></div><strong>₹{item.line_total}</strong></div>)}</div> : <div className="empty-cart"><span>🛒</span><p>Your cart is waiting.</p><small>Eligible dishes you choose will appear here.</small></div>}{cart && <div className="cart-summary"><div><span>Subtotal</span><strong>₹{cart.total}</strong></div><div><span>Estimated arrival</span><strong>{cart.eta_minutes ? `${cart.eta_minutes} min` : "—"}</strong></div>{cart.applied && <div className="constraint-box"><b>Safety checks</b><span>{cart.applied.diet} · no {cart.applied.excluded_allergens.join(", ") || "listed allergens"}</span>{cart.applied.effective_limit != null && <span>Budget cap ₹{cart.applied.effective_limit}</span>}</div>}</div>}{preview && <div className="preview-card"><p className="eyebrow">CHECKOUT PREVIEW</p><h3>Review before ordering</h3><p>Delivery to <b>{String(preview.address_label ?? "your active address")}</b></p><p className="expiry">Expires {new Date(String(preview.expires_at)).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</p>{approvalStage && <div className="approval-box"><strong>{approvalStage === "high" ? "Second approval required" : "Your approval is needed"}</strong><span>{approvalStage === "high" ? "This order is above ₹2,000." : "Only your authenticated browser can authorize placement."}</span><button className="primary" onClick={() => void approve(approvalStage)}>Approve {approvalStage === "high" ? "high-value" : "checkout"}</button><button className="decline" onClick={() => void decline()}>Decline preview</button></div>}</div>}</aside></div>{profileOpen && <div className="profile-drawer"><button className="close" onClick={() => setProfileOpen(false)}>×</button><p className="eyebrow">PROFILE</p><h2>Your safety defaults</h2><p>Diet: <b>{profile.diet}</b></p><p>Allergens: <b>{profile.allergens.join(", ") || "none listed"}</b></p><p>City: <b>{profile.city}</b></p><p className="fine-print">Change these in account settings before starting a new checkout. Genie never treats past orders as permission to relax them.</p></div>}</main>;
}
