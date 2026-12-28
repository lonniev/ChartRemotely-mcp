/**
 * Who you are, what you can spend and have spent, which screens are yours, the
 * clock your pictures are stamped in, and what is running — the shared
 * AccountPage's groups, with the wallet in Money and the screens and Siri
 * Shortcut in This site.
 */

import { useCallback, useEffect, useState } from "react";
import { Check, Link2, LogOut, Mic, Monitor, Trash2, X } from "lucide-react";
import { ProofRequiredError } from "@tollbooth-dpyc/web";
import {
  AccountPage,
  BalanceAndTopUp,
  LanguageChooser,
  Tx,
  useTimezone,
  type BuildInfoPanelClassNames,
  type Session,
  type UsageSummaryClassNames,
} from "@tollbooth-dpyc/web/react";
import { forgetDisplay, getShortcut, listDisplays, pairDisplay, type Display } from "../lib/chart";
import { displayNames, normalizeCode, orderDisplays, takenAgo } from "../lib/screens";
import { useT, WORDS } from "../i18n";

const card = "rounded-2xl border border-[var(--tb-line)] bg-[var(--tb-surface)] p-4";
const field =
  "rounded-lg border border-[var(--tb-line)] bg-transparent px-3 py-2.5 text-sm focus:border-[var(--tb-accent)] focus:outline-none";
const heading = "text-sm text-[var(--tb-muted)]";

const usageStyles: UsageSummaryClassNames = {
  root: card,
  header: "mb-3 flex items-center justify-between gap-3",
  heading,
  chip: "rounded-full border border-[var(--tb-line)] px-3 py-1 text-xs disabled:opacity-40",
  figures: "grid grid-cols-3 gap-2",
  figure: "rounded-xl bg-[var(--tb-surface-2)] px-3 py-2",
  value: "font-mono text-base tabular-nums",
  label: "text-[11px] text-[var(--tb-muted)]",
  subheading: "mt-4 mb-1 text-xs text-[var(--tb-muted)]",
  list: "divide-y divide-[var(--tb-line)]",
  row: "flex items-baseline gap-2 py-2 text-sm",
  tool: "min-w-0 flex-1 truncate font-mono text-xs",
  calls: "text-xs text-[var(--tb-muted)]",
  sats: "w-20 text-right font-mono text-xs tabular-nums text-[var(--tb-accent)]",
  loading: "text-sm text-[var(--tb-muted)]",
  error: "text-xs text-[var(--tb-err-ink)]",
  empty: "mt-3 text-sm text-[var(--tb-muted)]",
};

const buildStyles: BuildInfoPanelClassNames = {
  root: `${card} text-sm`,
  heading: `${heading} mb-2`,
  section: "mt-3 mb-1 text-[11px] uppercase tracking-wide text-[var(--tb-muted)]",
  row: "flex items-baseline gap-3 py-0.5",
  label: "w-28 flex-none text-xs text-[var(--tb-muted)]",
  value: "min-w-0 flex-1 break-words text-xs",
  link: "text-[var(--tb-accent)] hover:underline",
};

export default function Profile({ session }: { session: Session }) {
  const t = useT();
  return (
    <AccountPage
      npub={session.npub}
      heading={null}
      panels={{
        you: (
          <>
            <section className={card}>
              <LanguageChooser />
            </section>
            <p className="px-1 text-[11px] text-[var(--tb-muted)]">
              {session.canSign ? t("views.profile.signing") : t("views.profile.cached")}
            </p>
          </>
        ),
        money: <BalanceAndTopUp />,
        site: (
          <>
            <Displays />
            <Voice />
          </>
        ),
      }}
      usage={{ classNames: usageStyles }}
      timezone={{
        heading: null,
        label: t("views.profile.timezone"),
        note: () => t("views.profile.timezoneNote"),
        classNames: {
          root: "flex flex-col gap-2",
          label: heading,
          select: `${field} w-full bg-[var(--tb-surface)]`,
        },
      }}
      theme={false}
      build={{
        frontend: { version: __APP_VERSION__, source: "https://github.com/lonniev/ChartRemotely-mcp" },
        classNames: buildStyles,
      }}
      onSignOut={session.signOut}
      signOutLabel={
        <>
          <LogOut size={14} /> {t("views.profile.signOut")}
        </>
      }
      classNames={{
        root: "mx-auto max-w-[90rem] space-y-6 px-4 py-6",
        groupSummary: "mb-3 cursor-pointer text-sm uppercase tracking-wider text-[var(--tb-muted)]",
        groupBody: "grid grid-cols-[repeat(auto-fit,minmax(min(100%,26rem),1fr))] items-start gap-4",
        section: card,
        sectionNote: "mt-2 text-xs text-[var(--tb-muted)]",
        actions: "flex justify-end px-1 pb-4",
        signOut: "inline-flex items-center gap-1.5 rounded-full border border-[var(--tb-line)] px-3 py-1.5 text-xs",
      }}
    />
  );
}

function Displays() {
  const t = useT();
  const [, zone] = useTimezone();
  const [displays, setDisplays] = useState<Display[] | null>(null);
  const [error, setError] = useState("");
  const [confirming, setConfirming] = useState<string | null>(null);
  const [busy, setBusy] = useState<string | null>(null);

  const load = useCallback(() => {
    listDisplays()
      .then((d) => {
        setDisplays(orderDisplays(d));
        setError("");
      })
      .catch((e) => !(e instanceof ProofRequiredError) && setError((e as Error).message));
  }, []);

  useEffect(load, [load]);

  async function forget(agentId: string) {
    setBusy(agentId);
    setError("");
    try {
      await forgetDisplay(agentId);
      setConfirming(null);
      load();
    } catch (e) {
      if (!(e instanceof ProofRequiredError)) setError((e as Error).message);
    } finally {
      setBusy(null);
    }
  }

  const names = displayNames(displays ?? []);

  return (
    <section className={card}>
      <h2 className="mb-3 text-sm text-[var(--tb-muted)]">{t("views.profile.screens")}</h2>
      {displays?.length === 0 && <p className="text-sm text-[var(--tb-muted)]">{t("views.profile.none")}</p>}
      <ul className="divide-y divide-[var(--tb-line)]">
        {displays?.map((d) => {
          const name = names.get(d.agent_id) ?? d.label;
          return (
            <li key={d.agent_id} className="flex items-center gap-3 py-2.5">
              <Monitor size={18} className="text-[var(--tb-muted)]" aria-hidden="true" />
              <span className="min-w-0 flex-1 truncate text-sm">{name}</span>
              <span className="flex-none text-xs text-[var(--tb-muted)]" title={d.last_seen ?? undefined}>
                {d.last_seen ? takenAgo(d.last_seen, zone) : t("views.screens.neverSeen")}
              </span>
              {confirming === d.agent_id ? (
                <>
                  <span className="text-xs text-[var(--tb-muted)]">{t("views.profile.removeAsk")}</span>
                  <button
                    type="button"
                    onClick={() => void forget(d.agent_id)}
                    disabled={busy === d.agent_id}
                    aria-label={t("views.profile.removeYes", { name })}
                    className="rounded-full p-2 text-[var(--tb-err-ink)] disabled:opacity-40"
                  >
                    <Check size={18} />
                  </button>
                  <button
                    type="button"
                    onClick={() => setConfirming(null)}
                    aria-label={t("views.profile.keep")}
                    className="rounded-full p-2 text-[var(--tb-muted)]"
                  >
                    <X size={18} />
                  </button>
                </>
              ) : (
                <button
                  type="button"
                  onClick={() => setConfirming(d.agent_id)}
                  aria-label={t("views.profile.removeName", { name })}
                  title={t("views.profile.remove")}
                  className="rounded-full p-2 text-[var(--tb-muted)] hover:text-[var(--tb-err-ink)]"
                >
                  <Trash2 size={18} />
                </button>
              )}
            </li>
          );
        })}
      </ul>
      {error && <p className="mt-2 text-xs text-[var(--tb-err-ink)]">{error}</p>}
      <PairForm onPaired={load} />
    </section>
  );
}

function PairForm({ onPaired }: { onPaired: () => void }) {
  const t = useT();
  const [code, setCode] = useState("");
  const [label, setLabel] = useState("");
  const [busy, setBusy] = useState(false);
  const [msg, setMsg] = useState<{ ok: boolean; text: string } | null>(null);

  async function pair() {
    setBusy(true);
    setMsg(null);
    try {
      const d = await pairDisplay(code, label.trim() || "display");
      setMsg({ ok: true, text: t("views.profile.paired", { name: d.label }) });
      setCode("");
      setLabel("");
      onPaired();
    } catch (e) {
      if (!(e instanceof ProofRequiredError)) setMsg({ ok: false, text: (e as Error).message });
    } finally {
      setBusy(false);
    }
  }

  return (
    <div className="mt-4 border-t border-[var(--tb-line)] pt-4">
      <div className="mb-2 flex items-center gap-2 text-sm">
        <Link2 size={16} /> {t("views.profile.pairHeading")}
      </div>
      <p className="mb-3 text-xs text-[var(--tb-muted)]">
        <Tx ns={WORDS} k="views.profile.pairHow" components={{ cmd: <code className="font-mono" /> }} />
      </p>
      <div className="flex gap-2">
        <input
          value={code}
          onChange={(e) => setCode(normalizeCode(e.target.value))}
          placeholder={t("views.profile.codePlaceholder")}
          aria-label={t("views.profile.code")}
          autoCapitalize="characters"
          spellCheck={false}
          className={`${field} w-28 flex-none text-center font-mono tracking-widest`}
        />
        <input
          value={label}
          onChange={(e) => setLabel(e.target.value)}
          placeholder={t("views.profile.namePlaceholder")}
          aria-label={t("views.profile.name")}
          maxLength={40}
          className={`${field} min-w-0 flex-1`}
        />
      </div>
      <button
        type="button"
        onClick={() => void pair()}
        disabled={code.length !== 6 || busy}
        className="mt-3 w-full rounded-full bg-[var(--tb-accent)] py-2.5 text-sm font-medium text-[var(--tb-on-accent)] disabled:opacity-40"
      >
        {busy ? t("views.profile.pairing") : t("views.profile.pair")}
      </button>
      {msg && (
        <p className={`mt-2 text-xs ${msg.ok ? "text-[var(--tb-ok)]" : "text-[var(--tb-err-ink)]"}`}>{msg.text}</p>
      )}
    </div>
  );
}

function Voice() {
  const t = useT();
  const [url, setUrl] = useState("");
  useEffect(() => {
    getShortcut()
      .then((s) => setUrl(s.url))
      .catch(() => setUrl(""));
  }, []);
  if (!url) return null;
  return (
    <a href={url} className={`${card} flex items-center gap-3 text-sm hover:border-[var(--tb-accent)]`}>
      <Mic size={18} className="text-[var(--tb-accent)]" />
      <span className="flex-1">{t("views.profile.shortcut")}</span>
    </a>
  );
}
