{
  description = "Local Mac system monitoring: the whole machine, each app and the Claude plan limits scraped by VictoriaMetrics, and Claude Code and Codex telemetry in ClickHouse";

  inputs.nixpkgs.url = "github:NixOS/nixpkgs/nixpkgs-unstable";

  outputs = { nixpkgs, ... }:
    let
      pkgs = nixpkgs.legacyPackages.aarch64-darwin;

      sysmon-exporter = pkgs.buildGoModule {
        pname = "sysmon-exporter";
        version = "0";
        src = ./sysmon-exporter;
        vendorHash = null;
      };

      grafana = pkgs.fetchzip {
        name = "grafana-13.2.2";
        url = "https://dl.grafana.com/oss/release/grafana-13.2.2.darwin-arm64.tar.gz";
        hash = "sha256-DgGUmZOUaDOUmkjdgVLVSwjkLZP0S8SAAdghbZsHHKg=";
      };

      grafana-plugins = pkgs.fetchzip {
        name = "grafana-clickhouse-datasource-4.21.3";
        url = "https://grafana.com/api/plugins/grafana-clickhouse-datasource/versions/4.21.3/download?os=darwin&arch=arm64";
        extension = "zip";
        stripRoot = false;
        hash = "sha256-KIIWaR5gfv6M4VlaMtLeWd8YJMUBys1SuMZ+KUHhrYs=";
      };
    in
    {
      packages.aarch64-darwin = {
        inherit sysmon-exporter grafana grafana-plugins;
        inherit (pkgs) victoriametrics clickhouse;
        otelcol-contrib = pkgs.opentelemetry-collector-contrib;
      };

      devShells.aarch64-darwin.default = pkgs.mkShellNoCC {
        packages = [ sysmon-exporter pkgs.victoriametrics pkgs.go ];
      };
    };
}
