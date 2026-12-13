import re

from arya.tools.registry._args import text


async def flashcard_quiz(args: dict) -> str:
    topic = text(args, "topic", "flashcard_quiz")
    match = re.search(r"\d+", topic)
    num_questions = int(match.group()) if match else 3
    cleaned = re.sub(r"\s+", " ", re.sub(r"\d+", "", topic)).strip() or topic

    from arya.tools.study import flashcard_quiz as quiz

    return await quiz(topic=cleaned, num_questions=num_questions)


TOOL = {
    "name": "flashcard_quiz",
    "description": (
        "Generate flashcard quiz questions on any study topic. "
        "Use for: 'quiz me on X', 'test me on X', 'give me N questions on X'. "
        "Include the number in the topic parameter like: '3 questions on control theory'."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "topic": {
                "type": "string",
                "description": "The topic to generate questions on",
            },
        },
        "required": ["topic"],
    },
    "handler": flashcard_quiz,
    "danger": "safe",
}
