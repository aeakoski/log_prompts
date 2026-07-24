"""Minimal UV hello-world application with timely greetings."""

from datetime import datetime



def greeting_for(hour: int) -> str:
    """Return a greeting based on the hour of day (0–23)."""
    if 5 <= hour < 12:
        return "God förmiddag"  # Swedish
    if 12 <= hour < 18:
        return "Hyvää iltapäivää"  # Finnish
    return "God natt"  # Swedish


def main() -> None:
    now = datetime.now()
    greeting = greeting_for(now.hour)
    print(f"{greeting}, world!")


if __name__ == "__main__":
    main()
