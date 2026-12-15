"""Programmatic entry point for running a workfile or workspace."""

from workforce.__main__ import main as workforce_main


def main(url_or_path, nodes=None, wrapper=None, server_url=None):
    argv = ["space", "run", url_or_path] if url_or_path else ["space", "run"]
    if nodes:
        argv.extend(["--nodes", *nodes])
    if wrapper is not None:
        argv.extend(["--wrapper", wrapper])
    if server_url is not None:
        argv.extend(["--server-url", server_url])
    return workforce_main(argv)
