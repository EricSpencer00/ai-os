"""
AuraOS daemon entrypoint. Run with ./auraos.sh daemon or ./run.sh.
"""
from core.daemon import AuraOSDaemon


def main():
    AuraOSDaemon().run()


if __name__ == "__main__":
    main()
