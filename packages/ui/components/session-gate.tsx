import { useEffect, useState, type FormEvent, type ReactNode } from "react";
import { apiHeaders, oculusApiUrl } from "@/lib/api";

type SessionState = "checking" | "signed-out" | "signed-in" | "error";

export function SessionGate({ children }: { children: ReactNode }) {
  const [state, setState] = useState<SessionState>("checking");
  const [token, setToken] = useState("");
  const [error, setError] = useState("");

  async function checkSession() {
    try {
      const response = await fetch(`${oculusApiUrl}/auth/session`, {
        headers: apiHeaders(), credentials: "same-origin",
      });
      setState(response.ok ? "signed-in" : response.status === 401 ? "signed-out" : "error");
      if (response.status !== 401 && !response.ok) setError("Oculus authentication is unavailable.");
    } catch {
      setState("error");
      setError("Cannot connect to the Oculus API.");
    }
  }

  useEffect(() => { void checkSession(); }, []);

  async function signIn(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setError("");
    try {
      const response = await fetch(`${oculusApiUrl}/auth/session`, {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (!response.ok) throw new Error(response.status === 401 ? "The API token is invalid." : "Unable to start a browser session.");
      setToken("");
      await checkSession();
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Unable to sign in.");
    }
  }

  async function signOut() {
    await fetch(`${oculusApiUrl}/auth/session`, {
      method: "DELETE", credentials: "same-origin", headers: apiHeaders(),
    });
    setState("signed-out");
  }

  if (state === "checking") return <main className="session-screen"><p>Checking Oculus session…</p></main>;
  if (state !== "signed-in") return (
    <main className="session-screen">
      <form className="session-card" onSubmit={(event) => void signIn(event)}>
        <img src="/logo/oculus-wordmark.svg" alt="Oculus" width={132} height={26} />
        <h1>Sign in to Oculus</h1>
        <p>Enter the API token configured for this Oculus server. The browser keeps it only while signing in.</p>
        <label htmlFor="oculus-api-token">API token</label>
        <input id="oculus-api-token" type="password" autoComplete="current-password" value={token}
          onChange={(event) => setToken(event.target.value)} required />
        {error && <p className="notice error" role="alert">{error}</p>}
        <button className="btn btn-primary" type="submit">Create secure session</button>
      </form>
    </main>
  );
  return <><div className="session-active"><span>Session active</span><button type="button" onClick={() => void signOut()}>Sign out</button></div>{children}</>;
}
