"""JSON Schemas for Daily Biomed News V1.1 structured outputs."""

STAGES = [
    "已获批上市",
    "上市审评中",
    "III期临床",
    "I/II期临床",
    "临床前探索",
    "监管与行业动态",
]

BIOMED_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": [
        "summary",
        "stories",
        "watchlist",
        "verdict",
        "verification_note",
    ],
    "properties": {
        "summary": {
            "type": "array",
            "minItems": 2,
            "maxItems": 3,
            "items": {"type": "string", "minLength": 12},
        },
        "stories": {
            "type": "array",
            "minItems": 0,
            "maxItems": 5,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": [
                    "title",
                    "stage",
                    "disease_area",
                    "sources",
                    "check_status",
                    "credibility",
                    "what_happened",
                    "risks_and_limitations",
                    "distance_to_patients",
                    "why_it_matters",
                ],
                "properties": {
                    "title": {"type": "string", "minLength": 6},
                    "stage": {"type": "string", "enum": STAGES},
                    "disease_area": {"type": "string", "minLength": 2},
                    "sources": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 4,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "title", "url"],
                            "properties": {
                                "name": {"type": "string", "minLength": 1},
                                "title": {"type": "string", "minLength": 2},
                                "url": {"type": "string", "minLength": 10},
                            },
                        },
                    },
                    "check_status": {
                        "type": "string",
                        "enum": ["已核实", "部分核实"],
                    },
                    "credibility": {"type": "string", "enum": ["高", "中"]},
                    "what_happened": {"type": "string", "minLength": 40},
                    "risks_and_limitations": {"type": "string", "minLength": 25},
                    "distance_to_patients": {"type": "string", "minLength": 20},
                    "why_it_matters": {"type": "string", "minLength": 20},
                },
            },
        },
        "watchlist": {
            "type": "array",
            "minItems": 0,
            "maxItems": 3,
            "items": {
                "type": "object",
                "additionalProperties": False,
                "required": ["title", "stage", "summary", "follow_up", "sources"],
                "properties": {
                    "title": {"type": "string", "minLength": 4},
                    "stage": {"type": "string", "enum": STAGES},
                    "summary": {"type": "string", "minLength": 15},
                    "follow_up": {"type": "string", "minLength": 10},
                    "sources": {
                        "type": "array",
                        "minItems": 1,
                        "maxItems": 3,
                        "items": {
                            "type": "object",
                            "additionalProperties": False,
                            "required": ["name", "title", "url"],
                            "properties": {
                                "name": {"type": "string", "minLength": 1},
                                "title": {"type": "string", "minLength": 2},
                                "url": {"type": "string", "minLength": 10},
                            },
                        },
                    },
                },
            },
        },
        "verdict": {"type": "string", "minLength": 50},
        "verification_note": {"type": "string", "minLength": 15},
    },
}

AUDIT_SCHEMA = {
    "type": "object",
    "additionalProperties": False,
    "required": ["verdict", "issues", "revised_briefing"],
    "properties": {
        "verdict": {"type": "string", "enum": ["pass", "revise"]},
        "issues": {"type": "array", "items": {"type": "string"}},
        "revised_briefing": {
            "anyOf": [
                {"type": "null"},
                BIOMED_SCHEMA,
            ]
        },
    },
}
