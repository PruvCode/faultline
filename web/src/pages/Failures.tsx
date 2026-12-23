import { useTraces } from "../lib/api";
import { Button, Empty, ErrorState, Page, Skeleton } from "../ui/primitives";
import { TraceTable } from "../ui/traces";

export default function FailuresPage() {
  const q = useTraces({ outcome: "failure" });
  const items = q.data?.pages.flatMap((p) => p.items) ?? [];
  return (
    <Page title="Failures" lede="Runs that ended in failure. Open one to see what went wrong and where it likely began.">
      {q.data ? items.length ? (
        <>
          <TraceTable items={items} to={(t) => `/failures/${t.trace_id}`} />
          {q.hasNextPage && <Button className="mt-4" disabled={q.isFetchingNextPage} onClick={() => void q.fetchNextPage()}>Load more</Button>}
        </>
      ) : <Empty title="No failed runs" command="faultline demo">Nothing in this project has failed. The demo records a failing agent you can inspect.</Empty>
        : q.error ? <ErrorState error={q.error} retry={() => void q.refetch()} /> : <Skeleton rows={10} />}
    </Page>
  );
}
