"use client";
import { type FormEvent, useState } from "react";
import * as api from "../lib/api";
import { errorMessage } from "../lib/hooks";

export function AuthScreen({ onSignedIn }: { onSignedIn: () => void }) {
  const [email, setEmail] = useState("demo@local.test");
  const [password, setPassword] = useState("local-password");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");

  async function submit(event: FormEvent, create = false) {
    event.preventDefault();
    setBusy(true);
    setError("");
    try {
      await (create ? api.register(email, password) : api.login(email, password));
      onSignedIn();
    } catch (e) {
      setError(errorMessage(e));
    } finally {
      setBusy(false);
    }
  }

  return (
    <main className="auth">
      <form onSubmit={(e) => submit(e)}>
        <h1>Kite</h1>
        <p>Your private knowledge, instantly retrievable.</p>
        <label>Email<input type="email" autoComplete="username" value={email}
          onChange={(e) => setEmail(e.target.value)} required /></label>
        <label>Password<input type="password" autoComplete="current-password" value={password}
          onChange={(e) => setPassword(e.target.value)} minLength={10} required /></label>
        <div className="row">
          <button disabled={busy}>Sign in</button>
          <button type="button" className="ghost" disabled={busy} onClick={(e) => submit(e, true)}>
            Create account
          </button>
        </div>
        {error && <p className="form-error" role="alert">{error}</p>}
      </form>
    </main>
  );
}
