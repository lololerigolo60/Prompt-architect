# -*- coding: utf-8 -*-
"""
character_attributes.py
------------------------
Définition centralisée des attributs fixes utilisés par l'onglet
"Character" (CharacterBuilderPanel) de prompt_architect.py.

Chaque entrée du tableau CHARACTER_ATTRIBUTE_FIELDS est un triplet :
    (clé d'attribut affichée au LLM, libellé affiché dans l'UI, liste de
     valeurs proposées dans le menu déroulant)

Ce fichier ne contient aucune logique UI : il ne fait que déclarer la
donnée, pour pouvoir être éditée/étendue (ajout d'une race, d'une pose,
d'un accessoire, etc.) sans toucher au code de l'application principale.
"""

from typing import List, Tuple

CHARACTER_ATTRIBUTE_FIELDS: List[Tuple[str, str, List[str]]] = [
    ("Gender", "Gender", ["None", "Woman", "Man", "Non-binary", "Androgynous"]),

    ("Age", "Age", [
        "Child (5-10)", "Teenager (13-17)", "Young adult (18-25)",
        "Adult (26-40)", "Middle-aged (41-60)", "Elderly (60+)",
    ]),

    ("Animal Hybrid", "Animal Hybrid", [
        "None", "Humanoid Cat", "Humanoid Dog", "Humanoid Wolf", "Humanoid Fox",
        "Humanoid Rabbit", "Humanoid Bird", "Humanoid Dragon", "Humanoid Snake",
        "Humanoid Deer", "Humanoid Mermaid", "Humanoid Centaur", "Humanoid Bear",
        "Humanoid Mouse", "Humanoid Harpy", "Humanoid Faun", "Humanoid Shark",
        "Humanoid Bat", "Humanoid Lizard", "Humanoid Tiger",
    ]),

    ("Eye colour", "Eye colour", [
        "Blue", "Green", "Brown", "Hazel", "Grey", "Amber", "Black", "Heterochromia",
    ]),

    ("Skin tone", "Skin tone", [
        "Fair", "Pale", "Olive", "Tan", "Deep", "Dark", "Ashen/sickly",
    ]),

    ("Hair colour", "Hair colour", [
        "Black", "Brown", "Chestnut", "Blond", "Red", "Grey/Silver", "White",
        "Dyed (vivid colour)",
    ]),

    ("Hairstyle", "Hairstyle", [
        "Short Hair", "Long Hair", "Medium Hair", "Bald", "Buzz Cut",
        "Afro", "Dreadlocks", "Braids", "Ponytail", "Bun", "Bob Cut", "Pixie Cut",
        "Mohawk", "Curly Hair", "Wavy Hair", "Straight Hair", "Side Part", "Bangs",
        "Pigtails",
    ]),

    ("Accessory", "Accessory", [
        "Glasses", "Sunglasses", "Hat", "Cap", "Cigarette", "Brooch",
        "Jewellery", "Necklace", "Ring", "Watch", "Mask", "Scarf", "Gloves",
        "Belt", "Backpack", "Headphones", "Earrings", "Crown", "Tie",
    ]),

    ("Body Pose", "Body Pose", [
        "Standing Straight", "Standing Relaxed", "Standing Lean Forward",  "Sitting Cross-Legged", "Standing Lean Back", "Standing Wide Stance", "Sitting on Chair",
        "Lying Down Flat", "Lying Down", "Lying Down Side", "Lying Down Stomach", "Lying Down Legs Curled", "Leaning Against Wall", "Walking", "Running", "Jumping",
        "Kneeling", "Crouching", "Crouching Half-Squat", "Crouching Tiptoes", "Crossing Arms", "Crouching Defender", "One Leg Knee Raised", "One Leg Side Kick","Hands on Hips", "Reaching Up",
        "One Leg Tree Pose", "One Leg Hop", "One Leg Leaning Forward", "Waving Hand", "Pointing Finger", "Thinking Pose", "Fighting Stance",
        "Dancing Pose", "Meditating",
    ]),

    ("Facial Expression", "Facial Expression", [
        "Happy", "Sad", "Angry", "Surprised", "Disgusted", "Fearful",
        "Confused", "Excited", "Bored", "Flirting", "Winking", "Crying",
        "Laughing", "Smiling", "Frowning", "Pouting", "Shocked", "Smirking",
        "Yawning",
    ]),
]
