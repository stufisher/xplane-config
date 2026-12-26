# The A320's ECAM cyan, the checklist's results
ECAM_CYAN = "#00e5ff"
# A darker ECAM cyan for the app's primary colour, so white text on buttons
# stays readable
PRIMARY_COLOUR = "#00838f"
# Takeoff notes: wet set from the METAR, icing conditions
NOTE_COLOUR = "#ffc107"
# Fuel on board short of the block, or expected at the destination short of
# alternate and final reserve
FUEL_SHORT_COLOUR = "#f44336"
# Diversion text, as the diversion box shows it
DIVERT_COLOUR = "orange"
# Arrival changed in the landing popup, apart from the plan file
OVERRIDE_COLOUR = "#29b6f6"
# Arrow colours against the previous landing: better and worse
BETTER_COLOUR = "#4caf50"
WORSE_COLOUR = "#f44336"
# Colours of a landing part's own grade
PART_COLOURS = {"good": "#4caf50", "fair": "#ffc107", "bad": "#f44336"}


def coloured(text: str, grade: str | None) -> str:
    return (
        f'<span style="color: {PART_COLOURS[grade]}">{text}</span>' if grade else text
    )
