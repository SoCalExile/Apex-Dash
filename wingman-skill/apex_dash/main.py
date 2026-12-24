"""Apex Dash skill for Wingman AI (Skill API v3).

Lets a Wingman read and control the optional Apex Dash features over Dash's local
HTTP API on http://127.0.0.1:8765. Uses only the Python standard library.
"""
import asyncio
import difflib
import json
import urllib.error
import urllib.request
from typing import Optional

from skills.skill_base import Skill, tool

DASH_OFFLINE = "Apex Dash is not running on this PC, so I can't reach it."


class ApexDash(Skill):
    def __init__(self, config, settings, wingman):
        super().__init__(config=config, settings=settings, wingman=wingman)
        self.base_url = "http://127.0.0.1:8765"

    async def validate(self):
        errors = await super().validate()
        url = self.retrieve_custom_property_value("dash_url", errors)
        if isinstance(url, str) and url.strip():
            self.base_url = url.strip().rstrip("/")
        return errors

    # ------------------------------------------------------------ HTTP helpers (blocking; run in a thread)
    def _request(self, method: str, path: str, body: Optional[dict] = None):
        data = None if body is None and method == "GET" else json.dumps(body or {}).encode("utf-8")
        req = urllib.request.Request(self.base_url + path, data=data, method=method,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=6) as r:
                raw = r.read().decode("utf-8", "replace")
                status = r.status
        except urllib.error.HTTPError as e:
            status = e.code
            try:
                raw = e.read().decode("utf-8", "replace")
            except Exception:
                raw = ""
        except Exception:
            return None, 0
        try:
            return json.loads(raw) if raw else {}, status
        except Exception:
            return {}, status

    async def _call(self, method: str, path: str, body: Optional[dict] = None):
        return await asyncio.to_thread(self._request, method, path, body)

    @staticmethod
    def _err(data, status) -> str:
        if data is None:
            return DASH_OFFLINE
        if isinstance(data, dict):
            return str(data.get("error") or data.get("text") or f"Apex Dash answered with status {status}.")
        return f"Apex Dash answered with status {status}."

    async def _nav(self):
        data, status = await self._call("GET", "/api/nav/status")
        if data is None or status != 200 or not isinstance(data, dict) or not data.get("ok"):
            return None, self._err(data, status)
        return data, ""

    # ------------------------------------------------------------ tools
    @tool(description="Read Apex Dash navigation: current body, latitude/longitude, SCAR grid code, active target POI with bearing and distance, saved POIs and nearby POIs.")
    async def dash_nav_status(self) -> str:
        """Get the current Apex Dash navigation status."""
        nav, err = await self._nav()
        if nav is None:
            return err
        parts = []
        if nav.get("has_fix"):
            pos = f"You are on {nav.get('body') or 'an unknown body'}"
            if nav.get("lat") is not None and nav.get("lon") is not None:
                pos += f" at latitude {float(nav['lat']):.2f}, longitude {float(nav['lon']):.2f}"
            if nav.get("scar"):
                pos += f", SCAR grid {nav['scar']}"
            parts.append(pos + ".")
        else:
            parts.append("Dash has no position fix yet; ping the location first.")
        t = nav.get("target")
        if t:
            s = f"Target: {t.get('name')}"
            if t.get("distance_text"):
                s += f", {t['distance_text']} away"
            if t.get("bearing_deg") is not None:
                s += f", bearing {float(t['bearing_deg']):03.0f} degrees"
            if t.get("instruction"):
                s += f" ({t['instruction']})"
            parts.append(s + ".")
        else:
            parts.append("No NAV target is set.")
        near = nav.get("nearby") or []
        if near:
            parts.append("Nearby: " + ", ".join(
                f"{q.get('name')}" + (f" ({q.get('distance_text')})" if q.get("distance_text") else "") for q in near[:6]) + ".")
        saved = nav.get("pois") or []
        if saved:
            parts.append("Saved POIs: " + ", ".join(str(q.get("name")) for q in saved[:12]) + ".")
        return " ".join(parts)

    @tool(description="Make Apex Dash ping the player's location (types /showlocation in Star Citizen chat and reads the result).")
    async def dash_ping_location(self) -> str:
        """Trigger the Dash PING LOC (/showlocation) action."""
        data, status = await self._call("POST", "/api/showlocation", {})
        if data is None or status != 200 or not (isinstance(data, dict) and data.get("ok")):
            return self._err(data, status)
        return "Location ping sent from Apex Dash."

    @tool(description="Save the current location as a named POI in Apex Dash. Optionally give coordinates or a SCAR grid code instead of the current location.")
    async def dash_save_poi(self, name: str = "", coords: str = "") -> str:
        """Save a POI in Apex Dash.

        Args:
            name: Name for the POI (optional).
            coords: Optional coordinates or SCAR code, e.g. '12T-NF47 / G'. Leave empty to save the current location.
        """
        body = {}
        if name:
            body["name"] = str(name)[:48]
        if coords:
            body["coords"] = str(coords)
        data, status = await self._call("POST", "/api/nav/poi", body)
        if data is None or not (isinstance(data, dict) and data.get("ok")):
            return self._err(data, status)
        return str(data.get("text") or "POI saved.")

    @tool(description="Set the Apex Dash NAV target to a POI by name (matches saved POIs and nearby Star Map POIs).")
    async def dash_target_poi(self, name: str) -> str:
        """Set the active NAV target by POI name.

        Args:
            name: The POI name to navigate to.
        """
        nav, err = await self._nav()
        if nav is None:
            return err
        want = str(name or "").strip().lower()
        if not want:
            return "Tell me which POI to target."
        pool = [q for q in (nav.get("pois") or []) + (nav.get("nearby") or []) if q.get("id")]
        if not pool:
            return "There are no saved or nearby POIs in Apex Dash."
        best, score = None, 0.0
        for q in pool:
            n = str(q.get("name") or "").lower()
            s = difflib.SequenceMatcher(None, want, n).ratio()
            if want == n:
                s = 2.0
            elif want in n or n in want:
                s = max(s, 0.9)
            if s > score:
                best, score = q, s
        if best is None or score < 0.55:
            names = ", ".join(sorted({str(q.get("name")) for q in pool})[:10])
            return f"I couldn't find a POI called {name}. Known POIs: {names}."
        data, status = await self._call("POST", "/api/nav/target", {"id": best["id"]})
        if data is None or not (isinstance(data, dict) and data.get("ok")):
            return self._err(data, status)
        return str(data.get("text") or f"Target: {best.get('name')}")

    @tool(description="Apply a saved Apex Dash power preset by name or slot, e.g. Combat, NAV, Shields, or 1, 2, 3.")
    async def dash_set_power_preset(self, name: str) -> str:
        """Apply a saved power preset.

        Args:
            name: Preset label (CMBT, NAV, SHLD, ...) or slot number 1-3.
        """
        data, status = await self._call("POST", "/api/power_presets/apply", {"name": str(name or "")})
        if data is None or not (isinstance(data, dict) and data.get("ok")):
            return self._err(data, status)
        return str(data.get("text") or "Power preset applied.")

    @tool(description="Toggle the Apex Dash AFK macro on or off.")
    async def dash_toggle_afk(self) -> str:
        """Toggle AFK mode."""
        data, status = await self._call("POST", "/api/afk", {})
        if data is None or not (isinstance(data, dict) and data.get("ok")):
            return self._err(data, status)
        on = bool((data.get("afk") or {}).get("on"))
        return "AFK macro is now on." if on else "AFK macro is now off."

    @tool(description="Toggle the in-game Star Citizen chat (F12) through Apex Dash.")
    async def dash_toggle_chat(self) -> str:
        """Toggle in-game chat."""
        data, status = await self._call("POST", "/api/chat-toggle", {})
        if data is None or not (isinstance(data, dict) and data.get("ok")):
            return self._err(data, status)
        return "Chat toggled."
