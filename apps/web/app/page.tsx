"use client";

import { FormEvent, useEffect, useRef, useState } from "react";

type Profile = { user_id: string; diet: string; allergens: string[]; city: string; budget: number | null; version: number; address_id: string | null };
type CartItem = { dish_id: string; name: string; quantity: number; unit_price: number; line_total: number; allergens: string[]; spice_level: number };
type Cart = { version: number; items: CartItem[]; total: number; eta_minutes: number | null; applied?: { diet: string; excluded_allergens: string[]; effective_limit: number | null } };
type Order = { order_id: string; total: number; status: string; eta_minutes: number; events?: Array<{ seq: number; status: string; at: string }> };
type EventMessage = { kind: string; data: Record<string, unknown> };
type ChatMessage = { role: "user" | "assistant"; text: string; events?: EventMessage[] };
type ProfileDraft = { city: string; diet: string; allergens: string; budget: string };
type AddressDraft = { label: string; addressText: string; lat: string; lng: string };

const API = process.env.NEXT_PUBLIC_API_URL ?? (process.env.NODE_ENV === "development" ? "http://localhost:8000" : "");
const CITIES = ["Bengaluru", "Mumbai", "Delhi", "Hyderabad", "Pune", "Chennai"];

function csrf() {
  if (typeof document === "undefined") return "";
  return document.cookie.split("; ").find((part) => part.startsWith("twiggy_csrf="))?.split("=")[1] ?? "";
}

async function refreshSession(): Promise<boolean> {
  const response = await fetch(`${API}/api/auth/refresh`, {
    method: "POST",
    credentials: "include",
    headers: { "Content-Type": "application/json", "X-CSRF-Token": csrf() },
    body: "{}",
  });
  return response.ok;
}

async function api<T = unknown>(path: string, init: RequestInit = {}): Promise<T> {
  const request = () => {
    const headers = new Headers(init.headers);
    headers.set("Content-Type", "application/json");
    const token = csrf();
    if (token) headers.set("X-CSRF-Token", decodeURIComponent(token));
    return fetch(`${API}${path}`, { ...init, headers, credentials: "include" });
  };
  let response = await request();
  const method = (init.method ?? "GET").toUpperCase();
  if (response.status === 401 && (method === "GET" || method === "HEAD") && await refreshSession()) {
    response = await request();
  }
  const body = response.status === 204 ? null : await response.json();
  if (!response.ok) throw new Error(body?.error?.message ?? "Request failed");
  return body as T;
}

function parseSse(buffer: string, onEvent: (event: EventMessage) => void) {
  for (const block of buffer.split("\n\n")) {
    const data = block.split("\n").find((line) => line.startsWith("data: "))?.slice(6);
    if (data) {
      try {
        const parsed = JSON.parse(data) as { kind: string; data?: Record<string, unknown> };
        onEvent({ kind: parsed.kind, data: parsed.data ?? {} });
      } catch { /* incomplete SSE frame */ }
    }
  }
}

export default function Home() {
  const [profile, setProfile] = useState<Profile | null>(null);
  const [profileDraft, setProfileDraft] = useState<ProfileDraft>({ city: "Bengaluru", diet: "veg", allergens: "", budget: "" });
  const [addressDraft, setAddressDraft] = useState<AddressDraft>({ label: "Home", addressText: "", lat: "12.9716", lng: "77.5946" });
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
  const [orders, setOrders] = useState<Order[]>([]);
  const [draft, setDraft] = useState("");
  const [sending, setSending] = useState(false);
  const [streamError, setStreamError] = useState("");
  const [orderError, setOrderError] = useState("");
  const [approvalStage, setApprovalStage] = useState<"normal" | "high" | "revision" | null>(null);
  const [preview, setPreview] = useState<Record<string, unknown> | null>(null);
  const [profileOpen, setProfileOpen] = useState(false);
  const inputRef = useRef<HTMLInputElement>(null);

  async function restore() {
    try {
      const current = await api<Profile>("/api/profile");
      setProfile(current);
      setProfileDraft({ city: current.city, diet: current.diet, allergens: current.allergens.join(", "), budget: current.budget == null ? "" : String(current.budget) });
      const threads = await api<{ items: Array<{ thread_id: string }> }>("/api/genie/threads");
      const id = threads.items?.[0]?.thread_id ?? (await api<{ thread_id: string }>("/api/genie/threads", { method: "POST", body: "{}" })).thread_id;
      setThreadId(id);
      const thread = await api<{ messages: ChatMessage[] }>(`/api/genie/threads/${id}`);
      setMessages(thread.messages.filter((message) => message.role === "user" || message.role === "assistant"));
      setCart(await api<Cart>("/api/cart"));
      setOrders((await api<{ items: Order[] }>("/api/orders")).items ?? []);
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
    setProfile(null); setThreadId(null); setMessages([]); setCart(null); setOrders([]);
  }

  async function send(text = draft) {
    const value = text.trim();
    if (!value || !threadId || sending) return;
    setDraft(""); setSending(true); setStreamError("");
    setMessages((previous) => [...previous, { role: "user", text: value }]);
    const requestId = crypto.randomUUID();
    try {
      const requestTurn = () => fetch(`${API}/api/genie/threads/${threadId}/turn`, { method: "POST", credentials: "include", headers: { "Content-Type": "application/json", "X-CSRF-Token": decodeURIComponent(csrf()), "X-Request-ID": requestId }, body: JSON.stringify({ text: value, request_id: requestId }) });
      let response = await requestTurn();
      if (response.status === 401 && await refreshSession()) response = await requestTurn();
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
          if (event.kind === "recoverable_error" && event.data.code === "ADDRESS_REQUIRED") setProfileOpen(true);
          if (event.kind === "cart_update") setCart(event.data as unknown as Cart);
          if (event.kind === "preview_ready") setPreview(event.data);
          if (event.kind === "approval_required" || event.kind === "high_value_approval_required") {
            const stage = String(event.data.stage ?? "normal") as "normal" | "high" | "revision";
            setApprovalStage(stage);
            if (stage === "revision") setPreview((current) => current ?? { address_label: "active address", expires_at: new Date(Date.now() + 300_000).toISOString() });
          }
          setMessages((previous) => previous.map((message, index) => index === previous.length - 1 ? { ...message, text: assistantText, events: [...events] } : message));
        });
      }
      setCart(await api<Cart>("/api/cart"));
    } catch (error) { setStreamError(error instanceof Error ? error.message : "The stream was interrupted. Retry safely."); }
    finally { setSending(false); inputRef.current?.focus(); }
  }

  async function approve(stage: "normal" | "high" | "revision") {
    if (!threadId) return;
    try {
      if (stage === "revision") {
        const challenge = await api<{
          action_nonce: string;
          purpose: "default_override" | "constraint_revision";
          expected_version: number;
          proposal: Record<string, unknown>;
        }>(`/api/genie/threads/${threadId}/revision/challenge`, { method: "POST", body: "{}" });
        const applied = await api<{ cart: Cart }>(`/api/genie/threads/${threadId}/revision`, {
          method: "POST",
          body: JSON.stringify({
            action_nonce: challenge.action_nonce,
            expected_version: challenge.expected_version,
            purpose: challenge.purpose,
            proposal: challenge.proposal,
          }),
        });
        setCart(applied.cart); setApprovalStage(null);
        setMessages((previous) => [...previous, { role: "assistant", text: "The proposed safety revision was authorized and applied." }]);
        return;
      }
      const challenge = await api<{ action_nonce: string }>(`/api/genie/threads/${threadId}/approval/challenge`, { method: "POST", body: JSON.stringify({ stage }) });
      const committed = await api<{ placed?: boolean; requires_high?: boolean; order?: Order }>(`/api/genie/threads/${threadId}/approval`, { method: "POST", body: JSON.stringify({ stage, action_nonce: challenge.action_nonce }) });
      setApprovalStage(committed.requires_high ? "high" : null);
      if (committed.placed) {
        setPreview(null); setCart(await api<Cart>("/api/cart"));
        setOrders((previous) => committed.order ? [committed.order, ...previous] : previous);
        setMessages((previous) => [...previous, { role: "assistant", text: "Your order is placed. I’ll keep its status here." }]);
      } else {
        setMessages((previous) => [...previous, { role: "assistant", text: committed.requires_high ? "Normal approval recorded. A second approval is required for this high-value order." : stage === "high" ? "High-value approval recorded." : "Approval recorded." }]);
      }
    } catch (error) { setStreamError(error instanceof Error ? error.message : "Approval could not be recorded"); }
  }

  async function decline() {
    if (!threadId) return;
    try { await api(`/api/genie/threads/${threadId}/decline`, { method: "POST" }); setPreview(null); setApprovalStage(null); setMessages((previous) => [...previous, { role: "assistant", text: "Preview declined. Your cart is still editable." }]); }
    catch (error) { setStreamError(error instanceof Error ? error.message : "Decline could not be recorded"); }
  }

  async function mutate(dishId: string, quantity: number) {
    if (!cart) return;
    try { setCart(await api<Cart>("/api/cart/items", { method: "POST", body: JSON.stringify({ dish_id: dishId, quantity, operation: "set", expected_version: cart.version, request_id: crypto.randomUUID() }) })); }
    catch (error) { setStreamError(error instanceof Error ? error.message : "Cart changed; refresh and retry"); }
  }

  async function saveProfile() {
    if (!profile) return;
    try {
      const updated = await api<Profile>("/api/profile", { method: "PATCH", body: JSON.stringify({ city: profileDraft.city, diet: profileDraft.diet, allergens: profileDraft.allergens.split(",").map((value) => value.trim()).filter(Boolean), budget: profileDraft.budget ? Number(profileDraft.budget) : null, clear_budget: !profileDraft.budget, expected_version: profile.version }) });
      setProfile(updated); setProfileOpen(false); setCart(await api<Cart>("/api/cart"));
    } catch (error) { setStreamError(error instanceof Error ? error.message : "Profile could not be updated"); }
  }

  async function saveAddress() {
    if (!profile || !addressDraft.label.trim() || !addressDraft.addressText.trim()) {
      setStreamError("Enter a delivery address label and street/locality in Profile before saving.");
      return;
    }
    if (profileDraft.city !== profile.city) {
      setStreamError("Save the profile city first, then add an address in that city.");
      return;
    }
    const lat = Number(addressDraft.lat);
    const lng = Number(addressDraft.lng);
    if (!Number.isFinite(lat) || !Number.isFinite(lng) || lat < -90 || lat > 90 || lng < -180 || lng > 180) {
      setStreamError("Enter a valid latitude and longitude for the delivery address.");
      return;
    }
    try {
      const created = await api<{ id: string }>("/api/addresses", {
        method: "POST",
        body: JSON.stringify({ label: addressDraft.label, address_text: addressDraft.addressText, city: profile.city, lat, lng }),
      });
      const current = await api<Profile>("/api/profile");
      const updated = await api<Profile>("/api/profile/address", {
        method: "PUT",
        body: JSON.stringify({ address_id: created.id, expected_version: current.version }),
      });
      setProfile(updated);
      setCart(await api<Cart>("/api/cart"));
      setStreamError("");
    } catch (error) { setStreamError(error instanceof Error ? error.message : "Address could not be saved"); }
  }

  async function refreshOrder(orderId: string) {
    try { const updated = await api<Order>(`/api/orders/${orderId}`); setOrders((previous) => previous.map((order) => order.order_id === orderId ? updated : order)); }
    catch (error) { setOrderError(error instanceof Error ? error.message : "Order could not be refreshed"); }
  }

  if (!profile) return <main className="auth-shell"><section className="auth-card" aria-labelledby="auth-title"><div className="brand-mark">✦</div><p className="eyebrow">TWIGGY GENIE</p><h1 id="auth-title">A calmer way to order.</h1><p className="muted">Your authenticated food concierge, with every safety check visible before checkout.</p><div className="segmented" role="tablist"><button className={authMode === "login" ? "active" : ""} onClick={() => setAuthMode("login")}>Log in</button><button className={authMode === "signup" ? "active" : ""} onClick={() => setAuthMode("signup")}>Create account</button></div><form onSubmit={authenticate} className="stacked-form"><label>Email<input type="email" value={email} onChange={(event) => setEmail(event.target.value)} required /></label><label>Password<input type="password" minLength={10} value={password} onChange={(event) => setPassword(event.target.value)} required /></label>{authMode === "signup" && <><label>Delivery city<select value={city} onChange={(event) => setCity(event.target.value)}>{CITIES.map((value) => <option key={value}>{value}</option>)}</select></label><label>Diet<select value={diet} onChange={(event) => setDiet(event.target.value)}><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian</option></select></label><label>Allergens<input value={allergens} onChange={(event) => setAllergens(event.target.value)} placeholder="peanut, shellfish" /></label></>}{authError && <p className="error" role="alert">{authError}</p>}<button className="primary" type="submit">{authMode === "login" ? "Enter Genie" : "Start ordering"}</button></form><p className="fine-print">Credentials stay in the secure Twiggy session. Genie never sees your browser token.</p></section></main>;

  return <main className="app-shell"><header className="topbar"><div className="brand"><span className="brand-mark small">✦</span><span>Twiggy <em>Genie</em></span></div><div className="top-actions"><span className="city-pill">● {profile.city}</span><button className="ghost" onClick={() => setProfileOpen(!profileOpen)} aria-expanded={profileOpen}>Profile</button><button className="ghost" onClick={logout}>Log out</button></div></header><div className="app-grid"><aside className="conversation-rail"><p className="eyebrow">YOUR GENIE</p><button className="new-thread" onClick={async () => { const created = await api<{ thread_id: string }>("/api/genie/threads", { method: "POST", body: "{}" }); setThreadId(created.thread_id); setMessages([]); setPreview(null); }}>＋ New conversation</button><div className="rail-note">Ask naturally. Genie shows every catalogue lookup and waits for browser approval before ordering.</div><div className="trust-list"><span>✓ Diet-aware</span><span>✓ Allergen-safe filtering</span><span>✓ Browser approval</span></div><div className="order-history"><p className="eyebrow">ORDERS</p>{orderError && <span className="error">{orderError}</span>}{orders.length === 0 ? <small>No orders yet.</small> : orders.slice(0, 5).map((order) => <button className="order-row" key={order.order_id} onClick={() => void refreshOrder(order.order_id)}><span>{order.status}</span><strong>₹{order.total}</strong><small>{order.eta_minutes} min ETA</small></button>)}</div></aside><section className="chat-pane" aria-label="Genie conversation"><div className="chat-head"><div><p className="eyebrow">CONVERSATION</p><h1>What are we eating?</h1></div><span className={sending ? "status live" : "status"}>{sending ? "Genie is thinking" : "Ready"}</span></div><div className="messages" aria-live="polite">{messages.length === 0 && <div className="welcome"><div className="welcome-orb">✦</div><h2>Tell me what sounds good.</h2><p>I’ll search eligible dishes in {profile.city}, keep your {profile.diet} preference and allergens in view, and show the exact cart before anything is placed.</p><div className="suggestions"><button onClick={() => void send("Something spicy under ₹400")}>Something spicy under ₹400</button><button onClick={() => void send("A light Jain lunch")}>A light Jain lunch</button><button onClick={() => void send("My usual")}>My usual</button></div></div>}{messages.map((message, index) => <div className={`message-row ${message.role}`} key={`${index}-${message.text}`}><div className={`message ${message.role}`}>{message.role === "assistant" && <span className="message-icon">✦</span>}<p>{message.text || (sending && index === messages.length - 1 ? "…" : "")}</p>{message.events?.some((event) => event.kind === "tool_call_start") && <details className="trace"><summary>View safe tool activity</summary>{message.events.filter((event) => event.kind === "tool_call_start").map((event, eventIndex) => <span key={eventIndex}>↳ {String(event.data.name)} <small>verified MCP tool</small></span>)}</details>}</div></div>)}</div>{streamError && <div className="error-bar" role="alert">{streamError} <button onClick={() => setStreamError("")}>Dismiss</button></div>}<form className="composer" onSubmit={(event) => { event.preventDefault(); void send(); }}><input ref={inputRef} value={draft} onChange={(event) => setDraft(event.target.value)} disabled={sending} placeholder="Ask Genie to find dinner…" aria-label="Message Genie" /><button className="send" disabled={sending || !draft.trim()} aria-label="Send message">↑</button></form></section><aside className="cart-panel" aria-label="Live cart"><div className="cart-title"><div><p className="eyebrow">LIVE CART</p><h2>Your order</h2></div><span className="cart-count">{cart?.items.length ?? 0}</span></div>{cart?.items.length ? <div className="cart-lines">{cart.items.map((item) => <div className="cart-line" key={item.dish_id}><div className="dish-dot" /><div className="line-info"><strong>{item.name}</strong><small>₹{item.unit_price} · spice {item.spice_level}/5</small><div className="qty"><button onClick={() => void mutate(item.dish_id, Math.max(1, item.quantity - 1))} aria-label={`Decrease ${item.name}`}>−</button><span>{item.quantity}</span><button onClick={() => void mutate(item.dish_id, item.quantity + 1)} aria-label={`Increase ${item.name}`}>＋</button></div></div><strong>₹{item.line_total}</strong></div>)}</div> : <div className="empty-cart"><span>🛒</span><p>Your cart is waiting.</p><small>Eligible dishes you choose will appear here.</small></div>}{cart && <div className="cart-summary"><div><span>Subtotal</span><strong>₹{cart.total}</strong></div><div><span>Estimated arrival</span><strong>{cart.eta_minutes ? `${cart.eta_minutes} min` : "—"}</strong></div>{cart.applied && <div className="constraint-box"><b>Safety checks</b><span>{cart.applied.diet} · no {cart.applied.excluded_allergens.join(", ") || "listed allergens"}</span>{cart.applied.effective_limit != null && <span>Budget cap ₹{cart.applied.effective_limit}</span>}</div>}</div>}{preview && <div className="preview-card"><p className="eyebrow">CHECKOUT PREVIEW</p><h3>Review before ordering</h3><p>Delivery to <b>{String(preview.address_label ?? "your active address")}</b></p><p className="expiry">Expires {new Date(String(preview.expires_at)).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" })}</p>{approvalStage && <div className="approval-box"><strong>{approvalStage === "high" ? "Second approval required" : "Your approval is needed"}</strong><span>{approvalStage === "high" ? "This order is above ₹2,000." : "Only your authenticated browser can authorize placement."}</span><button className="primary" onClick={() => void approve(approvalStage)}>Approve {approvalStage === "high" ? "high-value" : "checkout"}</button><button className="decline" onClick={() => void decline()}>Decline preview</button></div>}</div>}</aside></div>{profileOpen && <div className="profile-drawer"><button className="close" onClick={() => setProfileOpen(false)} aria-label="Close profile">×</button><p className="eyebrow">PROFILE</p><h2>Your safety defaults</h2><label>City<select value={profileDraft.city} onChange={(event) => setProfileDraft({ ...profileDraft, city: event.target.value })}>{CITIES.map((value) => <option key={value}>{value}</option>)}</select></label><label>Diet<select value={profileDraft.diet} onChange={(event) => setProfileDraft({ ...profileDraft, diet: event.target.value })}><option value="veg">Vegetarian</option><option value="jain">Jain</option><option value="eggetarian">Eggetarian</option><option value="nonveg">Non-vegetarian</option></select></label><label>Allergens<input value={profileDraft.allergens} onChange={(event) => setProfileDraft({ ...profileDraft, allergens: event.target.value })} placeholder="peanut, shellfish" /></label><label>Default budget<input inputMode="numeric" value={profileDraft.budget} onChange={(event) => setProfileDraft({ ...profileDraft, budget: event.target.value })} placeholder="₹500" /></label><button className="primary" onClick={() => void saveProfile()}>Save safety defaults</button><p className="fine-print">Genie never treats past orders as permission to relax diet or allergens.</p><h3>Delivery address</h3><p className="fine-print">{profile.address_id ? "Active delivery address selected." : "No active delivery address yet. Add one here before searching dishes."}</p><label>Address label<input value={addressDraft.label} onChange={(event) => setAddressDraft({ ...addressDraft, label: event.target.value })} required /></label><label>Street and locality<input value={addressDraft.addressText} onChange={(event) => setAddressDraft({ ...addressDraft, addressText: event.target.value })} placeholder="Street and locality" required /></label><label>Latitude<input inputMode="decimal" value={addressDraft.lat} onChange={(event) => setAddressDraft({ ...addressDraft, lat: event.target.value })} required /></label><label>Longitude<input inputMode="decimal" value={addressDraft.lng} onChange={(event) => setAddressDraft({ ...addressDraft, lng: event.target.value })} required /></label><button className="primary" onClick={() => void saveAddress()}>Add and use address</button></div>}</main>;
}
