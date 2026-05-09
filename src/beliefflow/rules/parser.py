"""
Rule-based parser: extract structured observations from text using regex.

This is the RULE version (no LLM). The LLM ParserAgent will have the same output schema.
"""

import re
from ..core.schemas import ParserInput, ParserOutput, VisibleObject


# Gate pattern: "on X wall"
GATE_FACING_PATTERN = re.compile(r'on\s+(front|back|left|right)\s+wall')

# Object line pattern: "• name: direction, distance[, facing]"
OBJ_LINE_PATTERN = re.compile(
    r'[•\-\*]\s+'
    r'(?P<name>[^:]+):\s+'
    r'(?P<ego_dir>front-left|front-slight-left|front|front-slight-right|front-right|beyond-fov),\s+'
    r'(?P<dist>same distance|near|mid distance|slightly far|far|very far)'
    r'(?:,\s+(?P<facing>.+?))?'
    r'\s*$',
    re.MULTILINE
)

GATE_NAMES = {'red door', 'blue door', 'green door', 'yellow door', 'purple door',
              'orange door', 'black door', 'white door', 'brown door', 'gray door'}


class RuleParser:
    """Parse tos_base observation text into structured VisibleObjects."""

    def parse(self, input: ParserInput) -> ParserOutput:
        raw = input.raw_observation

        # Check for no objects
        if 'No objects in field of view' in raw or not raw.strip():
            return ParserOutput(no_objects_visible=True)

        objects = []
        for match in OBJ_LINE_PATTERN.finditer(raw):
            name = match.group('name').strip()
            ego_dir = match.group('ego_dir').strip()
            dist = match.group('dist').strip()
            facing_raw = match.group('facing')

            facing = None
            is_gate = name.lower() in GATE_NAMES or 'door' in name.lower()

            if facing_raw:
                facing_raw = facing_raw.strip().rstrip('.')
                if facing_raw.startswith('facing '):
                    facing = facing_raw.replace('facing ', '').strip()
                elif 'wall' in facing_raw:
                    facing = facing_raw.strip()  # "on left wall" etc.

            objects.append(VisibleObject(
                name=name,
                ego_dir=ego_dir,
                dist=dist,
                facing=facing,
                is_gate=is_gate,
            ))

        return ParserOutput(
            visible_objects=objects,
            no_objects_visible=len(objects) == 0,
        )
