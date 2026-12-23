import { useSearchParams } from "react-router";
import { useDataset, useDatasets } from "../lib/api";
import { plural, whenFull } from "../lib/format";
import { JsonView } from "../ui/JsonView";
import { cx, Empty, Load, Page } from "../ui/primitives";

export default function DatasetsPage() {
  const [params, setParams] = useSearchParams();
  const list = useDatasets();
  const name = params.get("name") ?? list.data?.[0]?.name ?? null;
  const one = useDataset(name);
  return (
    <Page title="Datasets" lede="Tasks with expected results. Experiments run every variant of an agent over the same dataset.">
      <Load query={list}>
        {(all) => !all.length ? <Empty title="No datasets yet" command="faultline demo">The demo adds a small one you can look at and run.</Empty> : (
          <div className="grid gap-x-10 gap-y-6 md:grid-cols-[230px_minmax(0,1fr)]">
            <ul className="border-t border-line-strong">
              {all.map((d) => (
                <li key={d.name} className="border-b border-line">
                  <button type="button" data-nav-item aria-current={d.name === name || undefined} onClick={() => setParams({ name: d.name })} className={cx("block w-full px-2 py-2 text-left hover:bg-chrome", d.name === name && "bg-raised")}>
                    <span className="block truncate font-medium">{d.name}</span>
                    <span className="text-xs text-ink-3">{plural(d.items, "task")}</span>
                  </button>
                </li>
              ))}
            </ul>
            <div className="min-w-0">
              <Load query={one}>
                {(d) => (
                  <>
                    <h2 className="text-lg font-semibold">{d.name}</h2>
                    <p className="mb-4 text-sm text-ink-2">{d.description} <span className="text-ink-3">{all.find((x) => x.name === d.name) && `Created ${whenFull(all.find((x) => x.name === d.name)!.created_at)}`}</span></p>
                    {d.items.length ? d.items.slice(0, 200).map((it) => (
                      <article key={it.id} className="grid gap-x-6 gap-y-3 border-t border-line py-4 lg:grid-cols-2">
                        <h3 className="mono font-bold lg:col-span-2">{it.id}</h3>
                        <JsonView label="Input" value={it.input} />
                        <JsonView label="Expected" value={it.expected} />
                        {it.rules.length > 0 && <JsonView label="Rules" value={it.rules} />}
                        {it.metadata && Object.keys(it.metadata).length > 0 && <JsonView label="Metadata" value={it.metadata} />}
                      </article>
                    )) : <p className="text-ink-3">This dataset has no tasks.</p>}
                    {d.items.length > 200 && <p className="text-sm text-ink-3">First 200 of {d.items.length} tasks.</p>}
                  </>
                )}
              </Load>
            </div>
          </div>
        )}
      </Load>
    </Page>
  );
}
