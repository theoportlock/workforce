"""Internal foreground entry point used by the background launcher."""

import argparse

from workforce.server import start_server


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--host", required=True)
    parser.add_argument("--port", type=int, required=True)
    parser.add_argument("--log-dir")
    parser.add_argument("--on-demand", action="store_true")
    args = parser.parse_args()
    start_server(False, args.host, args.port, args.log_dir, on_demand=args.on_demand)
