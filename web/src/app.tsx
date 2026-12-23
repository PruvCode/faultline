import type { ComponentType } from "react";
import { createBrowserRouter, Link, useRouteError } from "react-router";
import { Shell } from "./Shell";
import { Button, buttonClass, Empty, ErrorState, Page } from "./ui/primitives";

const page = (load: () => Promise<{ default: ComponentType }>) => async () => ({ Component: (await load()).default });

function Crash() {
  const error = useRouteError();
  return (
    <Page title="This page stopped working">
      <ErrorState error={error} retry={() => window.location.reload()} />
      <Button className="mt-4" onClick={() => window.location.assign("/")}>Go to overview</Button>
    </Page>
  );
}

const NotFound = () => (
  <Page title="Page not found">
    <Empty title="Nothing lives at this address" action={<Link to="/" className={buttonClass()}>Go to overview</Link>} />
  </Page>
);

export const router = createBrowserRouter([
  {
    element: <Shell />,
    errorElement: <Crash />,
    children: [
      {
        errorElement: <Crash />,
        children: [
          { index: true, lazy: page(() => import("./pages/Overview")) },
          { path: "traces", lazy: page(() => import("./pages/Traces")) },
          { path: "traces/:id", lazy: page(() => import("./pages/TraceDetail")) },
          { path: "traces/:id/graph", lazy: page(() => import("./pages/Graph")) },
          { path: "compare", lazy: page(() => import("./pages/CompareStart")) },
          { path: "compare/:baseline/:candidate", lazy: page(() => import("./pages/Compare")) },
          { path: "reports/:id", lazy: page(() => import("./pages/Report")) },
          { path: "failures", lazy: page(() => import("./pages/Failures")) },
          { path: "failures/:id", lazy: page(() => import("./pages/Failure")) },
          { path: "replay", lazy: page(() => import("./pages/Replay")) },
          { path: "datasets", lazy: page(() => import("./pages/Datasets")) },
          { path: "experiments", lazy: page(() => import("./pages/Experiments")) },
          { path: "experiments/:id", lazy: page(() => import("./pages/Experiment")) },
          { path: "tests", lazy: page(() => import("./pages/Tests")) },
          { path: "settings", lazy: page(() => import("./pages/Settings")) },
          { path: "*", element: <NotFound /> },
        ],
      },
    ],
  },
]);
