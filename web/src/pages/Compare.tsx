import { useMutation, useQueryClient } from "@tanstack/react-query";
import { ArrowLeftRight } from "lucide-react";
import { Link, useNavigate, useParams } from "react-router";
import { ComparisonView } from "../compare/ComparisonView";
import { compare, useCompare } from "../lib/api";
import { Button, buttonClass, CopyButton, ErrorState, Page, Skeleton } from "../ui/primitives";

export default function ComparePage() {
  const { baseline = "", candidate = "" } = useParams();
  const q = useCompare(baseline, candidate);
  const client = useQueryClient();
  const navigate = useNavigate();
  const save = useMutation({
    mutationFn: () => compare(baseline, candidate, true),
    onSuccess: async (r) => {
      await client.invalidateQueries({ queryKey: ["reports"] });
      if (r.id) await navigate(`/reports/${encodeURIComponent(r.id)}`);
    },
  });
  if (q.error && !q.data) {
    return (
      <Page title="Comparison">
        <ErrorState error={q.error} retry={() => void q.refetch()} />
        <Link className={`${buttonClass()} mt-4`} to={`/compare?baseline=${baseline}&candidate=${candidate}`}>Choose other runs</Link>
      </Page>
    );
  }
  if (!q.data) return <Page title="Comparing runs"><Skeleton rows={14} label="Aligning the two runs" /></Page>;
  return (
    <>
      {save.error && <div className="px-4 pt-6 md:px-8"><ErrorState error={save.error} retry={() => save.mutate()} /></div>}
      <ComparisonView
        key={`${baseline}/${candidate}`}
        report={q.data}
        actions={
          <>
            <Link className={buttonClass()} to={`/compare/${candidate}/${baseline}`}><ArrowLeftRight aria-hidden size={14} />Swap</Link>
            <CopyButton label="Copy link" text={window.location.href} />
            <Button variant="primary" disabled={save.isPending} onClick={() => save.mutate()}>{save.isPending ? "Saving" : "Save report"}</Button>
          </>
        }
      />
    </>
  );
}
