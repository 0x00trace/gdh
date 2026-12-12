class_name ArenaRules
## A global class no scene loads, for eval, --until and --trace to name (tests/test_live.py).

const GOAL_X := 400.0
const COLOR := Color.RED


static func double(x: int) -> int:
	return x * 2


## An instance method, for gdh live eval --file to call on an ArenaRules it makes: the class has no @tool.
func score(hits: int) -> int:
	return hits * 10 + int(GOAL_X)
