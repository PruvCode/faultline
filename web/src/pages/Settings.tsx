import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";
import { prune, useSettings } from "../lib/api";
import { bytes, count, plural, preview, sentence } from "../lib/format";
import { ThemeToggle } from "../Shell";
import { Button, Chip, Dialog, ErrorState, Facts, Load, Notice, Page, Section } from "../ui/primitives";

const yes = (v: unknown, on: string, off: string) => (v ? on : off);

export default function SettingsPage() {
  const q = useSettings();
  return (
    <Page title="Settings and privacy" lede="Everything FAULTLINE records stays on this machine. These settings are read from faultline.yaml and the command line.">
      <Load query={q} rows={12}>
        {({ policy: p, ...s }) => {
          const list = (k: string) => (Array.isArray(p[k]) ? (p[k] as unknown[]).map(String) : []);
          return (
            <>
              {s.server.remote && <Notice tone="warn" title="This server accepts connections from other machines">Anyone who can reach {s.server.host}:{s.server.port} can read every trace.</Notice>}
              {p.redact === false && <Notice tone="warn" title="Redaction is off">Passwords, keys and tokens in agent traffic are written to disk as they are.</Notice>}
              <Section title="What is recorded">
                <Facts items={[
                  ["Inputs", yes(p.capture_inputs, "Recorded", "Not recorded")],
                  ["Outputs", yes(p.capture_outputs, "Recorded", "Not recorded")],
                  ["Error messages", yes(p.capture_exceptions, "Recorded", "Not recorded")],
                  ["Secrets", yes(p.redact, "Masked before they reach disk. Pattern matching cannot recognise every secret.", "Not masked")],
                  ["Never captured", list("skip_names").length ? <Chips key="s" items={list("skip_names")} /> : "No tool or model is excluded"],
                  ["Your own fields", list("extra_sensitive_fields").length ? <Chips key="e" items={list("extra_sensitive_fields")} /> : "None added"],
                  ["Your own patterns", list("extra_patterns").length ? count(list("extra_patterns").length) : "None added"],
                  ["Masked fields", <details key="m"><summary className="link w-fit">{plural(list("sensitive_fields").length, "field name")}</summary><div className="mt-2"><Chips items={list("sensitive_fields")} /></div></details>],
                  ["Largest value kept", typeof p.max_value_bytes === "number" ? bytes(p.max_value_bytes) : "not reported"],
                ]} />
              </Section>
              <Section title="Storage">
                <Facts items={[
                  ["Project", s.project], ["Home", <span key="h" className="mono">{s.home}</span>], ["Database", <span key="d" className="mono">{s.database}</span>],
                  ...Object.entries(s.stats).map(([k, v]) => [sentence(k), v === null ? "not reported" : typeof v === "number" ? (k.endsWith("bytes") ? bytes(v) : count(v)) : preview(v)] as [string, string]),
                  ["Address", `${s.server.host}:${s.server.port}`], ["Offline", s.offline ? "Yes, no outside connection is made" : "No"],
                ]} />
              </Section>
              <Retention policy={s.retention} />
              <Section title="Appearance"><div className="flex items-center gap-3"><span className="text-sm text-ink-2">Theme</span><ThemeToggle /></div></Section>
            </>
          );
        }}
      </Load>
    </Page>
  );
}

const Chips = ({ items }: { items: string[] }) => <span className="flex flex-wrap gap-1">{items.map((i) => <Chip key={i}>{i}</Chip>)}</span>;

function Retention({ policy }: { policy: unknown }) {
  const [days, setDays] = useState("30");
  const [keep, setKeep] = useState("");
  const [confirm, setConfirm] = useState(false);
  const client = useQueryClient();
  const rule = { ...(days ? { older_than_days: Number(days) } : {}), ...(keep ? { keep_last: Number(keep) } : {}) };
  const valid = (days !== "" || keep !== "") && [days, keep].every((v) => v === "" || /^\d+$/.test(v));
  const dry = useMutation({ mutationFn: () => prune({ ...rule, dry_run: true }) });
  const real = useMutation({ mutationFn: () => prune({ ...rule, dry_run: false }), onSuccess: () => { setConfirm(false); dry.reset(); return client.invalidateQueries(); } });
  const edit = (f: (v: string) => void) => (e: React.ChangeEvent<HTMLInputElement>) => { f(e.target.value); dry.reset(); real.reset(); };
  const field = "mt-1 block h-8 w-28 rounded-md border border-line-strong bg-bg px-2.5 text-ink";
  const n = dry.data?.deleted;
  return (
    <Section title="Retention">
      <p className="mb-3 max-w-[72ch] text-sm text-ink-2">
        {policy && typeof policy === "object" && Object.values(policy).some((v) => v !== null) ? <>Configured rule: <span className="mono">{preview(Object.fromEntries(Object.entries(policy).filter(([, v]) => v !== null)))}</span>.</> : "No automatic rule is configured, so traces are kept until you delete them."}
      </p>
      <form className="flex flex-wrap items-end gap-3" onSubmit={(e) => { e.preventDefault(); if (valid) dry.mutate(); }}>
        <label className="text-sm text-ink-2">Older than, days<input inputMode="numeric" value={days} onChange={edit(setDays)} className={field} /></label>
        <label className="text-sm text-ink-2">Always keep newest<input inputMode="numeric" placeholder="none" value={keep} onChange={edit(setKeep)} className={field} /></label>
        <Button type="submit" disabled={!valid || dry.isPending}>{dry.isPending ? "Counting" : "Count matching traces"}</Button>
      </form>
      <div role="status" className="mt-3 text-sm">
        {n === 0 && "No trace matches. Nothing to delete."}
        {n !== undefined && n > 0 && <span className="flex flex-wrap items-center gap-3"><span>{plural(n, "trace")} would be deleted. Nothing has been deleted yet.</span><Button variant="danger" onClick={() => setConfirm(true)}>Delete {plural(n, "trace")}</Button></span>}
        {real.data && `${plural(real.data.deleted, "trace")} deleted.`}
      </div>
      {dry.error && <ErrorState error={dry.error} retry={() => dry.mutate()} />}
      <Dialog open={confirm} onOpenChange={setConfirm} title={`Delete ${plural(n ?? 0, "trace")}?`} description="The traces and their events are removed for good. Export any you want to keep first.">
        {real.error && <ErrorState error={real.error} />}
        <div className="flex justify-end gap-2"><Button onClick={() => setConfirm(false)}>Keep them</Button><Button variant="danger" disabled={real.isPending} onClick={() => real.mutate()}>{real.isPending ? "Deleting" : "Delete for good"}</Button></div>
      </Dialog>
    </Section>
  );
}
