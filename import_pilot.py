"""Copy only the previously verified pilot into this studio; never alter its source."""
from pathlib import Path
import shutil
import json
import drama_studio as core

def main():
    source = core.RENDER_ROOT / 'episodes' / 'season-01-episode-01-pilot'
    target = core.EPISODES_ROOT / source.name
    if target.exists():
        print('Pilot already imported; leaving existing edits intact.')
        return
    ep = json.loads((source / 'episode.json').read_text(encoding='utf-8'))
    for directory in ('references', 'rendered', 'queue', 'subtitles', 'edit'):
        (target / directory).mkdir(parents=True, exist_ok=True)
    def copy_media(value):
        if not value:
            return ''
        original = Path(value)
        if not original.is_absolute():
            original = source / original
        destination = target / ('rendered' if original.suffix == '.mp4' else 'references') / original.name
        shutil.copy2(original, destination)
        return str(destination)
    for character in ep['characters'].values():
        character['reference_image'] = copy_media(character.get('reference_image', ''))
    for shot in ep['shots']:
        shot['reference_image'] = copy_media(shot.get('reference_image', ''))
        shot['output_path'] = str(Path(copy_media(shot['output_path'])).relative_to(target))
        shot['preset_path'] = ''
        shot['import_note'] = 'Existing benchmark take. Later prompt edits are not proof of the original render settings.'
    ep['exports'] = {}
    core.save_episode(target, ep)
    core.prepare_presets(target)
    print('Imported pilot:', target)

if __name__ == '__main__':
    main()
