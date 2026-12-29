"""Topic filter for the two high-recall arXiv queries."""

import re


SOCIAL_OUTCOME = re.compile(
    r"\b(?:information (?:cascades?|diffusion|spread)|(?:misinformation|rumou?r) (?:diffusion|spread)|"
    r"(?:opinion|attitude|belief|stance|norm) (?:dynamics|drift|formation|evolution|changes?|updates?|shifts?)|"
    r"(?:social|public|collective|political|group) (?:beliefs?|opinions?|norms?|attitudes?|preferences?)|"
    r"mental states?|(?:social|political|opinion|group) polari[sz]ation|echo chambers?|"
    r"collective action|social contagion|intergroup cooperation|voting behavio[u]?r)\b"
)
STUDY = re.compile(
    r"\b(?:simulat\w*|predict\w*|forecast\w*|model(?:ed|led|ing|ling)|measur\w*|"
    r"stud(?:y|ies|ied|ying)|experiment\w*|evaluat\w*|test(?:s|ed|ing)?|reproduc\w*|track\w*)\b"
)


def studies_social_outcome(title, abstract):
    # An engineering paper may mention social interaction while evaluating latency or motion.
    # Look for a specific social outcome in the title, or in a clause describing its study.
    title = re.sub(r"[\s\-–—]+", " ", title.casefold())
    abstract = re.sub(r"[\s\-–—]+", " ", abstract.casefold())
    if SOCIAL_OUTCOME.search(title) and STUDY.search(title + " " + abstract):
        return True
    return any(SOCIAL_OUTCOME.search(clause) and STUDY.search(clause)
               for clause in re.split(r"[.!?;]", abstract))
