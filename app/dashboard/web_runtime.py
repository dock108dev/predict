"""Supervise the web server and its background workers."""

import signal
import subprocess
import sys
from threading import Event


from app.collection.current_policy import load_operating_mode, novig_only


def commands_for(args):
    commands = [[sys.executable, "-m", "app.dashboard.opportunity_board", *args]]
    if not novig_only():
        commands.append([sys.executable, "-m", "app.research.novig_paper_automation"])
    return commands


def main():
    load_operating_mode()
    stop = Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, lambda *_: stop.set())
    args = sys.argv[1:]
    if '--local' in args:
        args.remove('--local')
    commands = commands_for(args)
    children = []
    try:
        for command in commands:
            children.append(subprocess.Popen(command))
        while not stop.wait(0.5):
            for child in children:
                if child.poll() is not None:
                    return child.returncode or 1
        return 0
    finally:
        for child in children:
            if child.poll() is None:
                child.terminate()
        for child in children:
            try:
                child.wait(timeout=4)
            except subprocess.TimeoutExpired:
                child.kill()
                child.wait()


if __name__ == "__main__":
    sys.exit(main())
