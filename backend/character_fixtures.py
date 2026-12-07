"""Example character seeds from the owner's production records (v1.6 C2-05).

These are test fixtures. The application seed MUST NOT insert them. File names are not triggers:
Tara's TARA file uses T4R4. Jen and Len have no LoRAs yet (C2-03).
"""

# LoRA files sit under a FLUX/FRIENDS-style folder. Paths in tests are relative to FLUX_LORA_ROOT.
EXAMPLE_CHARACTERS: list[dict] = [
    {"name": "Sid", "description": "Sid", "loras": [
        {"file": "SID", "trigger": "SID", "strength": 1.0, "seed": 202, "is_keeper": True}]},
    {"name": "Deb", "description": "Deb", "loras": [
        {"file": "DEB", "trigger": "DEB", "strength": 1.0, "seed": 1101, "is_keeper": True}]},
    {"name": "Lance", "description": "Lance", "loras": [
        {"file": "LANCE", "trigger": "LANCE", "strength": 1.0, "seed": 1102, "is_keeper": True,
         "known_issues": "weak likeness"}]},
    {"name": "Kristen", "description": "Kristen", "loras": [
        {"file": "KRISTEN", "trigger": "KRISTEN", "strength": 1.0, "seed": 1103, "is_keeper": True}]},
    {"name": "Nick", "description": "Nick", "loras": [
        {"file": "NICK", "trigger": "NICK", "strength": 1.0, "seed": None, "is_keeper": False},
        {"file": "NICK2", "trigger": "NICK", "strength": 1.0, "seed": 1104, "is_keeper": True}]},
    {"name": "Sierra", "description": "Sierra", "loras": [
        {"file": "SIERRA", "trigger": "SIERRA", "strength": 1.0, "seed": 1105, "is_keeper": True},
        {"file": "SIERRA2", "trigger": "SIERRA", "strength": 1.0, "seed": None, "is_keeper": False,
         "known_issues": "the word SIERRA drew a mountain; the trigger is the token, not the filename"}]},
    {"name": "Tara", "description": "Tara", "loras": [
        # Owner decision, December 7, 2026: TARA (trigger T4R4) is the keeper; TARA_BL is kept on disk, not the keeper.
        {"file": "TARA", "trigger": "T4R4", "strength": 1.0, "seed": 1106, "is_keeper": True},
        {"file": "TARA_BL", "trigger": "TARA", "strength": 1.0, "seed": 1106, "is_keeper": False,
         "known_issues": "not the keeper (owner, 2026-12-07): renders a different, blonde woman"}]},
    {"name": "Jen", "description": "Jen", "loras": []},
    {"name": "Len", "description": "Len", "loras": []},
]
