Output assets/demo.gif

Require make
Require python3

Set Shell "bash"
Set FontSize 14
Set Width 1150
Set Height 680
Set Padding 18
Set TypingSpeed 30ms
Set Theme "TokyoNight"

Type "make test"
Enter
Sleep 5s

Type ".venv/bin/python examples/agent_client.py | head -n 30"
Enter
Sleep 4s
