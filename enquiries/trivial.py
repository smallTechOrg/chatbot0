"""What counts as a trivial customer message: a greeting, thanks or an acknowledgement says nothing new."""

# Matched case-insensitively in SQL (Postgres regex): up to three of these words, with spaces and punctuation between.
_TRIVIAL_WORDS = (
    "hi+|hello+|hey+|hola|namaste|good (?:morning|afternoon|evening|night)|there|ok+|okay|k+|alright|"
    "thanks|thank you|thankyou|thank u|thx|ty|so much|a lot|sure|yes|yeah|yep|yup|no|nope|fine|cool|great|"
    "nice|noted|got it|done|bye|goodbye|please|pls|👍|🙏|👌|😊|🙂|😀|❤️"
)
TRIVIAL_MESSAGE_PATTERN = rf"^\s*(?:(?:{_TRIVIAL_WORDS})[\s!.,?~-]*){{1,3}}$"
