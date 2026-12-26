# ###################################################################################
#
# Copyright 2025 Ben Deda
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#    http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
#
# ###################################################################################
"""Behavioural tests for Entity/Collection/Project backed by a real project on disk."""
from pathlib import Path

import pytest
from pxr import Kind, Sdf, Usd, Vt

from deda.core._config import ProjectConfig
from deda.core.types._asset import Asset
from deda.core.types._collection import Collection
from deda.core.types._element import Element
from deda.core.types._entity import Entity, _layer_is_anonymous
from deda.core.types._project import Project


@pytest.fixture
def project(tmp_path):
    return Project.create(name='Proj', rootdir=tmp_path / 'proj')


@pytest.fixture
def backed(tmp_path):
    """An Entity whose prim lives on a file-backed layer, as for a real asset."""
    stage = Usd.Stage.CreateNew(str(tmp_path / 'backed.usda'))
    prim = stage.DefinePrim('/Hero', 'Scope')
    stage.SetDefaultPrim(prim)
    entity = Entity('Hero', None)
    entity.prim = prim
    entity._stage = stage   # keep the stage alive for the prim
    return entity


@pytest.fixture
def tree(project):
    """A project with an Assets collection containing a Hero asset."""
    assets = project.add_collection('Assets')
    hero = assets.add_asset('Hero')
    return project, assets, hero


class TestEntityBasics:
    def test_prim_path_for_root_and_children(self):
        root = Entity('Root', None)
        child = Entity('Child', root)
        grandchild = Entity('Grand', child)
        assert root.prim_path == '/Root'
        assert child.prim_path == '/Child'
        assert grandchild.prim_path == '/Child/Grand'

    def test_metadata_is_empty_without_a_prim(self):
        entity = Entity('E', None)
        assert entity.metadata == {}
        assert entity.get_metadata('title', 'dflt') == 'dflt'
        assert entity.metadata_path is None

    def test_path_of_a_non_project_entity_is_empty(self):
        assert Entity('E', None).path == Path()

    def test_project_path_is_the_rootdir(self, project):
        assert project.path == project.rootdir

    def test_project_walks_up_the_parents(self, tree):
        project, assets, hero = tree
        assert hero.project is project and assets.project is project


class TestMetadata:
    def test_set_and_get_metadata_round_trip(self, backed):
        backed.set_metadata('title', 'The Hero')
        assert backed.get_metadata('title') == 'The Hero'
        assert backed.metadata['title'] == 'The Hero'
        assert backed.get_metadata('missing', 7) == 7

    def test_set_metadata_persists_to_disk(self, backed, tmp_path):
        backed.set_metadata('description', 'on disk')
        assert 'on disk' in (tmp_path / 'backed.usda').read_text()

    def test_get_edit_target_is_a_persistent_layer(self, backed):
        layer = backed.get_edit_target()
        assert layer is not None and not layer.anonymous

    def test_asset_prim_resolves_on_a_real_project(self, tree):
        _, _, hero = tree
        assert hero.prim.IsValid()

    def test_invalid_prim_reads_as_empty_and_cannot_be_written(self, tree):
        _, assets, _ = tree
        ghost = Asset('Ghost', assets)
        assert ghost.get_edit_target() is None
        assert ghost.get_metadata('k', 'd') == 'd'
        assert ghost.metadata == {}
        with pytest.raises(RuntimeError):
            ghost.set_metadata('k', 'v')

    def test_set_metadata_raises_when_there_is_no_edit_target(self, backed, monkeypatch):
        monkeypatch.setattr(Entity, 'get_edit_target', lambda self: None)
        with pytest.raises(RuntimeError, match='edit target'):
            backed.set_metadata('k', 'v')

    def test_edit_target_of_the_pseudo_root_is_the_root_layer(self):
        stage = Usd.Stage.CreateInMemory()
        holder = Entity('h', None)
        holder.prim = stage.GetPseudoRoot()
        assert holder.get_edit_target() == stage.GetRootLayer()

    def test_edit_target_is_none_for_anonymous_layers(self):
        stage = Usd.Stage.CreateInMemory()
        holder = Entity('A', None)
        holder.prim = stage.DefinePrim('/A')
        assert holder.get_edit_target() is None

    def test_layer_is_anonymous_fallbacks(self):
        class Old:
            identifier = 'anon:0x1'

        class Named:
            identifier = '/some/file.usda'

        class Nameless:
            pass

        assert _layer_is_anonymous(Old())
        assert not _layer_is_anonymous(Named())
        assert _layer_is_anonymous(Nameless())


class TestFromPrim:
    def test_group_kind_makes_a_collection_else_an_asset(self, project):
        stage = Usd.Stage.CreateInMemory()
        group = stage.DefinePrim('/G', 'Scope')
        Usd.ModelAPI(group).SetKind(Kind.Tokens.group)
        model = stage.DefinePrim('/M', 'Scope')
        assert isinstance(Entity.from_prim(group, project), Collection)
        assert isinstance(Entity.from_prim(model, project), Asset)

    def test_requires_parent_and_a_valid_prim(self, project):
        stage = Usd.Stage.CreateInMemory()
        prim = stage.DefinePrim('/X')
        with pytest.raises(ValueError, match='parent'):
            Entity.from_prim(prim, None)
        with pytest.raises(ValueError, match='invalid'):
            Entity.from_prim(stage.GetPrimAtPath('/nope'), project)
        with pytest.raises(ValueError, match='invalid'):
            Entity.from_prim(None, project)


class TestFromPath:
    def test_missing_path_is_none(self, tmp_path):
        assert Entity.from_path(str(tmp_path / 'nope')) is None

    def test_project_root_dir(self, project):
        found = Entity.from_path(str(project.rootdir))
        assert isinstance(found, Project) and found.rootdir == project.rootdir

    def test_a_dir_without_dedaverse_is_none(self, tmp_path):
        assert Entity.from_path(str(tmp_path)) is None

    def test_unrelated_file_types_are_none(self, tmp_path):
        f = tmp_path / 'notes.txt'
        f.write_text('x')
        assert Entity.from_path(str(f)) is None

    def test_metadata_usda_resolves_to_an_entity_with_the_same_name(self, tree):
        project, assets, hero = tree
        top_asset = project.add_asset('Top')
        sub = assets.add_collection('Villains')
        ogre = sub.add_asset('Ogre')
        for entity in (assets, hero, top_asset, sub, ogre):
            found = Entity.from_path(str(entity.metadata_path))
            assert type(found) is type(entity) and found.name == entity.name
            assert found.prim_path == entity.prim_path

    def test_metadata_usda_without_the_expected_prim_uses_the_default_prim(self, tree):
        """A file whose prims do not mirror its location still resolves by its default prim."""
        _, assets, _ = tree
        path = assets.children_metadata_dir / 'Moved.usda'
        stage = Usd.Stage.CreateNew(str(path))
        prim = stage.DefinePrim('/Original', 'Scope')
        Usd.ModelAPI(prim).SetKind(Kind.Tokens.group)
        stage.SetDefaultPrim(prim)
        stage.GetRootLayer().Save()
        assert type(Entity.from_path(str(path))) is Collection

    def test_content_file_resolves_to_an_element(self, tree):
        project, _, _ = tree
        folder = project.rootdir / 'Assets' / 'Hero'
        folder.mkdir(parents=True, exist_ok=True)
        content = folder / 'hero_model.usda'
        content.write_text('#usda 1.0\n')
        found = Entity.from_path(str(content))
        assert isinstance(found, Element) and found.name == 'hero_model'

    def test_content_file_parents_have_their_real_types(self, tree):
        project, assets, _ = tree
        ogre = assets.add_collection('Villains').add_asset('Ogre')
        found = Entity.from_path(str(_content_file(project, 'Assets/Villains/Ogre')))
        chain = [found.parent, found.parent.parent, found.parent.parent.parent, found.parent.parent.parent.parent]
        assert [(type(e), e.name) for e in chain[:3]] == [
            (Asset, 'Ogre'), (Collection, 'Villains'), (Collection, 'Assets')]
        assert chain[3] is project
        assert chain[0].prim_path == ogre.prim_path

    def test_project_metadata_file_resolves_to_the_project(self, tree):
        project, _, _ = tree
        assert Entity.from_path(str(project.metadata_path)) is project

    def test_user_settings_file_is_none(self, tree):
        project, _, _ = tree
        assert project.stage and project.user_settings_path.is_file()
        assert Entity.from_path(str(project.user_settings_path)) is None

    def test_usda_outside_any_project_is_none(self, tmp_path):
        stray = tmp_path / 'stray.usda'
        stray.write_text('#usda 1.0\n')
        assert Entity.from_path(str(stray)) is None


class TestProjectFileLookup:
    """Which .usda in .dedaverse is the project's, when collections and user settings sit next to it."""

    @pytest.mark.parametrize('reverse', [False, True])
    def test_project_found_whatever_the_directory_order(self, tree, monkeypatch, reverse):
        project, assets, _ = tree
        iterdir = Path.iterdir
        monkeypatch.setattr(Path, 'iterdir', lambda self: iter(sorted(iterdir(self), reverse=reverse)))
        assert Entity.from_path(str(project.rootdir)) is project
        assert Entity.from_path(str(assets.metadata_path)).project is project
        assert Entity.from_path(str(_content_file(project, 'Assets/Hero'))).project is project

    def test_project_config_decides(self, tree):
        """Two files look like projects (a renamed project leaves its old file): project.cfg names the current one."""
        project, _, _ = tree
        current = Project.create(name='New', rootdir=project.rootdir)
        current.add_collection('Props')
        ProjectConfig(name='Anything', rootdir=str(project.rootdir), prim_name='New').save()
        assert Entity.from_path(str(project.rootdir)) is current

    @pytest.mark.parametrize('text', ['not json', '{}', '[]', '{"name": "x", "rootdir": "", "prim_name": "Gone"}'])
    def test_unusable_project_config_is_ignored(self, tree, text):
        project, _, _ = tree
        (project.metadata_dir / 'project.cfg').write_text(text)
        assert Entity.from_path(str(project.rootdir)) is project

    def test_project_without_children_beside_an_orphan_is_found_by_directory_name(self, tmp_path):
        project = Project.create(name='My Film', rootdir=tmp_path / 'My Film')
        project.add_collection('Assets')
        project.remove_child('Assets')      # leaves Assets.usda on disk
        assert Entity.from_path(str(project.rootdir)) is project

    def test_undecidable_project_file_is_none_with_a_warning(self, tmp_path, caplog):
        project = Project.create(name='Film', rootdir=tmp_path / 'elsewhere')
        project.add_collection('Assets')
        project.remove_child('Assets')
        assert Entity.from_path(str(project.rootdir)) is None
        assert 'Assets.usda, Film.usda' in caplog.text

    def test_unreadable_metadata_file_is_skipped(self, tree):
        project, _, _ = tree
        (project.metadata_dir / 'Broken.usda').write_text('#usda 1.0\n(((')
        assert Entity.from_path(str(project.rootdir)) is project

    def test_dedaverse_dir_without_usda_files_is_none(self, tmp_path):
        (tmp_path / '.dedaverse').mkdir()
        assert Entity.from_path(str(tmp_path)) is None
        stray = tmp_path / 'art' / 'a.usda'
        stray.parent.mkdir()
        stray.write_text('#usda 1.0\n')
        assert Entity.from_path(str(stray)) is None


class TestProject:
    def test_paths_and_names(self, project):
        assert project.metadata_dir == project.rootdir / '.dedaverse'
        assert project.metadata_path.is_file()
        assert project.user_settings_path.name == 'user_settings.usda'
        assert project.prim_path == f'/{project.prim_name}'
        assert project.asset_directory_for_prim_path('/Assets/Monsters') == project.rootdir / 'Assets' / 'Monsters'

    def test_stage_is_cached(self, project):
        stage = project.stage
        assert project.stage is stage

    def test_stage_is_created_for_a_project_without_metadata(self, tmp_path):
        root = tmp_path / 'bare'
        root.mkdir()
        bare = Project(name='Bare', rootdir=root)
        assert bare.stage.GetDefaultPrim().IsValid()
        assert bare.metadata_path.is_file()

    def test_sort_order_round_trip(self, tree):
        project, assets, _ = tree
        assert project.get_collection_sort_order(assets.prim_path) is None
        project.set_collection_sort_order(assets.prim_path, ['b', 'a'])
        assert project.get_collection_sort_order(assets.prim_path) == ['b', 'a']
        assert project.get_collection_sort_order('/nothing') is None
        assert project.user_settings_path.is_file()

    def test_sort_order_is_stored_on_the_composed_prim(self, tree):
        project, assets, _ = tree
        villains = assets.add_collection('Villains')
        project.set_collection_sort_order(villains.prim_path, ['b', 'a'])
        assert list(villains.prim.GetCustomDataByKey('sort_order')) == ['b', 'a']
        assert [p.GetName() for p in project.stage.GetPseudoRoot().GetAllChildren()] == ['Proj']
        saved = Sdf.Layer.OpenAsAnonymous(str(project.user_settings_path))
        assert saved.GetPrimAtPath('/Proj/Assets/Villains').customData['sort_order'] == ['b', 'a']

    def test_sort_order_saved_by_older_versions_is_read_then_moved(self, tree):
        project, assets, _ = tree
        villains = assets.add_collection('Villains')
        session = project.stage.GetSessionLayer()
        for path, order in (('/Assets', ['x', 'y']), ('/Assets/Villains', ['b', 'a'])):
            Sdf.CreatePrimInLayer(session, path).customData = {'sort_order': Vt.StringArray(order)}
        assert project.get_collection_sort_order(villains.prim_path) == ['b', 'a']

        project.set_collection_sort_order(villains.prim_path, ['a', 'b'])
        assert project.get_collection_sort_order(villains.prim_path) == ['a', 'b']
        assert not session.GetPrimAtPath('/Assets/Villains')
        assert project.get_collection_sort_order(assets.prim_path) == ['x', 'y']    # the other one is untouched

    def test_moving_an_old_sort_order_keeps_other_custom_data(self, tree):
        project, assets, _ = tree
        session = project.stage.GetSessionLayer()
        Sdf.CreatePrimInLayer(session, '/Assets').customData = {'sort_order': Vt.StringArray(['a']), 'note': 'mine'}
        project.set_collection_sort_order(assets.prim_path, ['b'])
        assert dict(session.GetPrimAtPath('/Assets').customData) == {'note': 'mine'}

    def test_sort_order_does_not_bring_back_a_removed_collection(self, tree):
        project, assets, _ = tree
        project.set_collection_sort_order(assets.prim_path, ['Hero'])
        project.remove_child('Assets')
        assert project.get_immediate_children() == []

    def test_sort_order_with_an_unusable_stored_value(self, tree):
        project, assets, _ = tree
        prim = project.stage.OverridePrim(assets.prim_path)
        prim.SetCustomDataByKey('sort_order', 5)
        assert project.get_collection_sort_order(assets.prim_path) is None

    def test_save_session_layer_without_a_stage_is_a_noop(self, tmp_path):
        Project(name='n', rootdir=tmp_path).save_session_layer()

    def test_find_or_create_finds_and_creates(self, tmp_path):
        made = Project.find_or_create(name='P', rootdir=tmp_path / 'p')
        found = Project.find_or_create(name='P', rootdir=tmp_path / 'p')
        assert made.metadata_path == found.metadata_path


class TestCollection:
    def test_add_and_remove_child_references(self, tree):
        _, assets, _ = tree
        assets.add_asset('Villain')
        assert (assets.children_metadata_dir / 'Villain.usda').is_file()
        assert 'Villain' in assets.metadata_path.read_text()
        assert assets.remove_child('Villain') is True
        assert assets.remove_child('Villain') is False
        assert 'Villain' not in assets.metadata_path.read_text()

    def test_add_asset_rejects_invalid_names(self, tree):
        _, assets, _ = tree
        with pytest.raises(ValueError):
            assets.add_asset('not valid')

    def test_children_of_a_collection_missing_from_the_stage_are_empty(self, tree):
        _, assets, _ = tree
        assert Collection('Ghost', assets).get_immediate_children() == []

    def test_children_of_a_project_level_collection_are_listed(self, tree):
        """Collection children must be found under the project's root prim on the composed stage."""
        project, assets, _ = tree
        sub = assets.add_collection('Villains')
        sub.add_asset('Ogre')
        assert {c['name']: c['is_collection'] for c in assets.get_immediate_children()} == {'Hero': False, 'Villains': True}
        assert [c['name'] for c in Collection('Villains', assets).get_immediate_children()] == ['Ogre']
        assert assets.prim.IsValid()
        assert Asset('Ogre', sub).prim.IsValid()

    def test_child_files_use_a_root_prim_name_as_default_prim(self, tree):
        """defaultPrim must be a prim name, not a path; the parent's reference addresses the nested leaf by prim path."""
        from pxr import Sdf
        _, assets, hero = tree
        sub = assets.add_collection('Villains')
        ogre = sub.add_asset('Ogre')
        for entity, leaf in ((assets, '/Assets'), (hero, '/Assets/Hero'), (sub, '/Assets/Villains'), (ogre, '/Assets/Villains/Ogre')):
            layer = Sdf.Layer.FindOrOpen(str(entity.metadata_path))
            assert layer.defaultPrim == 'Assets'
            assert layer.GetPrimAtPath(Sdf.Path(leaf))
        sub_layer = Sdf.Layer.FindOrOpen(str(sub.metadata_path))   # keep the layer alive while its specs are used
        ref = sub_layer.GetPrimAtPath(Sdf.Path('/Assets/Villains/Ogre')).referenceList.prependedItems[0]
        assert str(ref.primPath) == '/Assets/Villains/Ogre'

    def test_repair_metadata_converts_legacy_path_default_prims(self, tree):
        from pxr import Sdf
        project, assets, hero = tree
        sub = assets.add_collection('Villains')
        ogre = sub.add_asset('Ogre')
        legacy = {hero: '/Assets/Hero', sub: '/Assets/Villains', ogre: '/Assets/Villains/Ogre'}
        for entity, leaf in legacy.items():        # rewrite the files the way older versions wrote them
            layer = Sdf.Layer.FindOrOpen(str(entity.metadata_path))
            layer.defaultPrim = leaf
            layer.Save()
        for parent, name in ((project, 'Assets'), (assets, 'Hero'), (assets, 'Villains'), (sub, 'Ogre')):
            layer = Sdf.Layer.FindOrOpen(str(parent.metadata_path))
            refs = layer.GetPrimAtPath(Sdf.Path(parent.prim_path + '/' + name)).referenceList
            refs.prependedItems = [Sdf.Reference(refs.prependedItems[0].assetPath)]
            layer.Save()
        project._stage = None
        assert project.repair_metadata() == 3
        assert project.repair_metadata() == 0
        for entity in legacy:
            assert Sdf.Layer.FindOrOpen(str(entity.metadata_path)).defaultPrim == 'Assets'
            found = Entity.from_path(str(entity.metadata_path))
            assert type(found) is type(entity)
            assert found.prim_path == entity.prim_path
        assert [c['name'] for c in assets.get_immediate_children()] == ['Hero', 'Villains']
        assert [c['name'] for c in Collection('Villains', assets).get_immediate_children()] == ['Ogre']
        assert ogre.prim.IsValid() and hero.prim.IsValid()

    def test_repair_metadata_keeps_deleted_and_ordered_references_matching(self, tree):
        """A stronger layer that deletes a legacy reference must still delete it once the reference is retargeted."""
        from pxr import Sdf
        project, assets, hero = tree
        _make_legacy(assets, hero)
        legacy_ref = Sdf.Reference(_reference_to(assets, 'Hero').assetPath)
        stronger = Sdf.Layer.CreateNew(str(project.metadata_dir / 'Stronger.usda'))
        stronger.subLayerPaths.append('./Assets.usda')
        spec = Sdf.CreatePrimInLayer(stronger, '/Assets/Hero')
        spec.referenceList.deletedItems = [legacy_ref]
        spec.referenceList.orderedItems = [legacy_ref]
        stronger.Save()
        assert Usd.ModelAPI(Usd.Stage.Open(stronger).GetPrimAtPath('/Assets/Hero')).GetKind() == ''
        project._stage = None
        assert project.repair_metadata() == 1
        assert Usd.ModelAPI(Usd.Stage.Open(stronger).GetPrimAtPath('/Assets/Hero')).GetKind() == ''
        assert [str(ref.primPath) for ref in spec.referenceList.deletedItems] == ['/Assets/Hero']
        assert [str(ref.primPath) for ref in spec.referenceList.orderedItems] == ['/Assets/Hero']

    @pytest.mark.parametrize('add', ['add_asset', 'add_collection'])
    def test_recreating_a_legacy_child_replaces_its_old_reference(self, tree, add):
        """The old reference has no prim path, so it would now bring in the file's root prim as Hero/Hero."""
        project, assets, hero = tree
        _make_legacy(assets, hero)
        project._stage = None
        again = getattr(assets, add)('Hero')
        assert again.prim.IsValid()
        assert [str(child.GetPath()) for child in again.prim.GetChildren()] == []
        assert str(_reference_to(assets, 'Hero').primPath) == '/Assets/Hero'

    def test_repair_metadata_without_a_metadata_dir_does_nothing(self, tmp_path):
        assert Project(name='n', rootdir=tmp_path).repair_metadata() == 0

    def test_repair_metadata_skips_unreadable_files(self, tree):
        project, assets, hero = tree
        _make_legacy(assets, hero)
        broken = assets.children_metadata_dir / 'Broken.usda'
        broken.write_text('not a usd file')
        assert project.repair_metadata() == 1
        assert broken.read_text() == 'not a usd file'

    def test_stage_path_without_a_default_prim_is_unchanged(self, project):
        project.stage.ClearDefaultPrim()
        assert project.stage_path_for('/Assets/Hero') == '/Assets/Hero'

    def test_project_children_come_from_the_default_prim(self, tree):
        project, _, _ = tree
        names = [c['name'] for c in project.get_immediate_children()]
        assert names == ['Assets']
        assert project.get_immediate_children()[0]['type'] in ('Collection', 'Asset')


def _make_legacy(parent, child):
    """Rewrite a child's file and the parent's reference to it the way older versions wrote them."""
    from pxr import Sdf
    layer = Sdf.Layer.FindOrOpen(str(child.metadata_path))
    layer.defaultPrim = child.prim_path
    layer.Save()
    layer = Sdf.Layer.FindOrOpen(str(parent.metadata_path))
    references = layer.GetPrimAtPath(child.prim_path).referenceList
    references.prependedItems = [Sdf.Reference(references.prependedItems[0].assetPath)]
    layer.Save()


def _reference_to(parent, name):
    """The only reference that the parent's file holds for a child."""
    from pxr import Sdf
    layer = Sdf.Layer.FindOrOpen(str(parent.metadata_path))
    items = list(layer.GetPrimAtPath(f'{parent.prim_path}/{name}').referenceList.GetAddedOrExplicitItems())
    assert len(items) == 1, items
    return items[0]


def _content_file(project, folder):
    """Create an empty USD art file in ``folder`` under the project root and return its path."""
    path = project.rootdir / folder / 'art.usda'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('#usda 1.0\n')
    return path
