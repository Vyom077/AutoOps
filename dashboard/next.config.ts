import type { NextConfig } from "next";

const nextConfig: NextConfig = {
  // plain files, served by the AutoOps API process (autoops/api/dashboard.py): no Node at runtime
  output: "export",
  poweredByHeader: false,
  agentRules: false,
};

export default nextConfig;
