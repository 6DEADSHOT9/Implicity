# The learning-only export includes behaviour events

The learning-only export carries the behaviour events as well as the learned settings and decisions. Leaving them out would make a smaller file, and was rejected: beliefs are recomputed from events (ADR 0003), so without them a fresh install would keep what had already been applied and lose everything still being learned. The events hold no content, and they may refer to conversations that were not exported, which is harmless (ADR 0036). How much history the file carries may be refined later.
