"""One message of the user, from the question to the end of the answer.

`run` holds the order of the phases, and `state` what they share. The phases are in the files of their kind:
`opening` finds what fits the question, `asking` asks the model, `answer` reads what it wrote, `tools` runs its
calls, `stuck` helps a model that goes in circles, and `ending` looks whether it really is finished.
"""
