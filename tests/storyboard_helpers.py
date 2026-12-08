"""Builders shared by the storyboard tests."""
from deda.plugins.storyboard import Cut, Plate, ShotSpec, StageTake, Transition


def make_cut(durations=(48, 72, 24), transitions=None) -> Cut:
    """A cut of shots SH0010, SH0020 ... with one plate each at frame 0."""
    cut = Cut(sequence='SQ010', fps=24)
    for position, duration in enumerate(durations):
        shot_id = f'SH{(position + 1) * 10:04d}'
        shot = ShotSpec(id=shot_id, duration=duration)
        shot.plates.append(Plate(id=f'p{position}', file=f'Sequences/SQ010/{shot_id}/boards/{shot_id}_boards_a_v001.png'))
        cut.shots.append(shot)
    for index, transition in (transitions or {}).items():
        cut.shots[index].transition_in = transition
    return cut


def make_take(take_id='t1', stage='final', status='candidate', **kwargs) -> StageTake:
    return StageTake(id=take_id, stage=stage, file=f'Sequences/SQ010/SH0010/{stage}/{take_id}.mp4', status=status, **kwargs)


def dissolve(frames: int) -> Transition:
    return Transition(kind='dissolve', frames=frames)
