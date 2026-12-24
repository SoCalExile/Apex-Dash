Apex Dash skill for Wingman AI
==============================

Optional. Apex Dash works fully on its own without Wingman AI; this skill only
lets Wingman AI talk to Dash.

Install (Windows)
-----------------
1. Close Wingman AI.
2. Copy this whole "apex_dash" folder into:

       %APPDATA%\ShipBit\WingmanAI\custom_skills\

   so you end up with:

       %APPDATA%\ShipBit\WingmanAI\custom_skills\apex_dash\main.py
       %APPDATA%\ShipBit\WingmanAI\custom_skills\apex_dash\default_config.yaml

   (Paste %APPDATA%\ShipBit\WingmanAI\custom_skills into the File Explorer
   address bar. You can also use Wingman AI's "open custom skills directory".)
3. Start Wingman AI, open the Wingman you use, go to its Skills and switch on
   "Apex Dash".
4. Start Apex Dash. Then try, for example:
     "What's my SCAR grid?"
     "Ping my location."
     "Save this spot as Base."
     "Navigate to <POI name>."
     "Apply the Combat power preset."
     "Toggle AFK."  /  "Toggle chat."

If Apex Dash is not running, the Wingman simply says so.

Dash side
---------
In Apex Dash CONFIG > BETTY there is a "Wingman AI Bridge" switch (on by
default, idle while Wingman AI is not running) and "Auto-mute Betty" so Betty
does not talk over Wingman.
