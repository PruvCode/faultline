import { useExperiments } from "../lib/api";
import { Empty, Load, Page } from "../ui/primitives";
import { ExperimentTable } from "../ui/reports";

export default function ExperimentsPage() {
  const q = useExperiments();
  return (
    <Page title="Experiments" lede="Several variants of an agent, run over the same tasks and compared pair by pair.">
      <Load query={q}>{(x) => x.length ? <ExperimentTable items={x} /> : <Empty title="No experiments yet" command="faultline demo">The demo runs a small one, offline.</Empty>}</Load>
    </Page>
  );
}
