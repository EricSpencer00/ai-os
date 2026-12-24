"""
Intent mapper for special commands in AuraOS
Maps specific intents directly to pre-built commands
"""
import os
import re
import shlex
import logging

class IntentMapper:
    def __init__(self):
        self.base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        self.commands_dir = os.path.join(self.base_dir, "commands")
        self.mappings = self._load_mappings()
        
    def _load_mappings(self):
        """Load the intent to command mappings"""
        return {
            # Only map intents a command answers exactly; everything else goes
            # to the LLM.
            r"(?i)^\W*(show|get|print|display|give me)?\s*(me\s+)?(the\s+|my\s+)?(system|os)\s+(info|information)\W*$": "system/info.py",
        }
        
    def get_command_for_intent(self, intent):
        """
        Find a pre-built command that matches the given intent
        
        Args:
            intent: The user's natural language intent
            
        Returns:
            str: Shell command that runs it, if found, None otherwise
        """
        for pattern, command_path in self.mappings.items():
            if re.match(pattern, intent):
                full_path = os.path.join(self.commands_dir, command_path)
                if os.path.exists(full_path):
                    logging.info(f"Found pre-built command for intent: {intent[:50]}...")
                    return f"python3 {shlex.quote(full_path)}"
                else:
                    logging.warning(f"Mapped command not found: {full_path}")
        
        return None
