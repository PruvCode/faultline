import { useReports } from "../lib/api";
import { Empty, Load, Page } from "../ui/primitives";
import { ReportTable } from "../ui/reports";

export default function TestsPage() {
  const q = useReports("regression_test", 200);
  return (
    <Page title="Tests" lede="Results of regression tests: recorded behaviour, replayed against the current agent and checked again.">
      <Load query={q}>
        {(r) => r.length ? <ReportTable items={r} /> : <Empty title="No test has run yet" command="faultline test">Turn a recorded run into a regression test, then run it here or in CI.</Empty>}
      </Load>
    </Page>
  );
}
