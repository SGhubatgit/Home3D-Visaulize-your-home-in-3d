import type { Metadata } from "next";

import { OpsDashboard } from "@/features/ops/components/ops-dashboard";

export const metadata: Metadata = {
  title: "Operations",
  description: "Metrics and traces for administrators (P3-OBSERVABILITY-001).",
};

/** Administrators only - the API answers 401/403 to anyone else, and the page says so. */
export default function Page() {
  return <OpsDashboard />;
}
