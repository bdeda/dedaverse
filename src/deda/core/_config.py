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
"""Layered configuration system for Dedaverse.

Configuration is layered in priority order (later layers override earlier):
1. **Site config** - System-wide settings from ``DEDAVERSE_SITE_CONFIG`` env var.
   Used by system administrators or pipeline teams.
2. **User config** - Per-user settings at ``~/.dedaverse/user.cfg``.
3. **Project config** - Per-project settings at ``{project_root}/.dedaverse/project.cfg``.

Use ``LayeredConfig.instance()`` to access the singleton. It loads site and user
config at startup. Project config is loaded on demand via ``current_project`` or
``get_project()``.

Config classes use ``dataclasses_json`` for JSON serialization.
"""

__all__ = [
    'AppConfig',
    'LayeredConfig',
    'PluginConfig',
    'ProjectConfig',
    'ServiceConfig',
    'SiteConfig',
    'UserConfig',
]

import os
import json
import logging
import shutil
import tempfile
from datetime import datetime
from pathlib import Path
from typing import Any

from dataclasses import dataclass, field
from dataclasses_json import dataclass_json


log = logging.getLogger(__name__)


def _sanitize_prim_name(display_name: str) -> str:
    """Convert a display name to a valid USD prim identifier.

    Replaces spaces and invalid characters with underscore; ensures the result
    starts with a letter or underscore so it is valid for Tf.IsValidIdentifier.
    """
    if not display_name or not display_name.strip():
        return 'Project'
    s = ''.join(c if c.isalnum() or c == '_' else '_' for c in display_name.strip())
    s = s.strip('_') or 'Project'
    if s[0].isdigit():
        s = '_' + s
    return s


@dataclass_json
@dataclass(eq=False)
class AppConfig:
    """Configuration for a DCC or tool application.

    Attributes:
        name: Application display name.
        version: Version string (e.g. "2024.1").
        command: Executable or command to launch.
        icon_path: Path to application icon.
        install_url: URL for download/installation.
        help_url: URL for documentation or help.
        enabled: Whether the app is enabled for use.
    """

    name: str
    version: str
    command: str
    icon_path: str

    install_url: str
    help_url: str
    enabled: bool

    def __eq__(self, other):
        if not isinstance(other, AppConfig):
            return NotImplemented
        return self.name == other.name

    def __hash__(self):
        return hash(self.name)
    

@dataclass_json
@dataclass(eq=False)
class PluginConfig:
    """Configuration for a Dedaverse plugin.

    Attributes:
        name: Plugin name (e.g. "perforce", "jira").
        version: Plugin version string.
        enabled: Whether the plugin is enabled.
        installed: Whether the plugin is installed.
        url: URL for plugin discovery or installation.
    """

    name: str
    version: str
    enabled: bool
    installed: bool
    url: str

    def __eq__(self, other):
        return self.name == other.name and self.version == other.version 
    
    def __hash__(self):
        return hash((self.name, self.version))    
    

@dataclass_json
@dataclass(eq=False)
class ServiceConfig:
    """Configuration for a REST-based service.

    Services are parameterized APIs (e.g. Perforce, Jira) exposed in the UI.

    Attributes:
        name: Service name (e.g. "perforce", "jira").
        enabled: Whether the service is enabled.
        url: Base URL for the service.
        params: Optional list of parameter names or values.
    """

    name: str
    enabled: bool
    url: str
    params: list[str] = field(default_factory=list)

    def __eq__(self, other):
        # We compare name only because we do not want projects and users 
        # to be able to override the services with their own (ie, Perforce, Jira, etc.)
        return self.name == other.name  
    
    def __hash__(self):
        return hash(self.name)  # ServiceConfig only compares by name, no version field    
    

@dataclass_json
@dataclass
class SiteConfig:
    """Site-wide configuration for all users and projects.

    Loaded from the path in ``DEDAVERSE_SITE_CONFIG`` env var. Used by system
    administrators or pipeline teams to define studio defaults.

    Attributes:
        name: Studio or site name.
        plugin_urls: URLs for plugin discovery and updates, in priority order.
        plugins: List of plugin configurations.
        services: List of service configurations.
        apps: List of application configurations.
        projects: Map of project name to rootdir (predefined projects).
    """

    name: str | None = None
    plugin_urls: list[str] = field(default_factory=list)
    plugins: list[PluginConfig] = field(default_factory=list)
    services: list[ServiceConfig] = field(default_factory=list)
    apps: list[AppConfig] = field(default_factory=list)
    projects: dict[str, str] = field(default_factory=dict)

    def __hash__(self):
        return hash(self.name)

    @property
    def is_writable(self) -> bool:
        """True if the site config file can be written."""
        site_config_path = os.getenv('DEDAVERSE_SITE_CONFIG')
        if not site_config_path:
            # No site config file means it's a default in-memory config, which is not writable
            return False
        site_config_file = Path(site_config_path)
        if not site_config_file.is_file():
            # File doesn't exist yet, check if we can create it
            site_config_dir = site_config_file.parent
            return os.access(site_config_dir, os.W_OK) if site_config_dir.exists() else False
        return os.access(site_config_file, os.W_OK)

    @classmethod
    def load(cls) -> 'SiteConfig | None':
        """Load site config from DEDAVERSE_SITE_CONFIG path.

        Returns:
            SiteConfig if the env var is set and file exists, else None.
        """
        site_config_path = os.getenv('DEDAVERSE_SITE_CONFIG')
        if not site_config_path:
            return
        site_config_file = Path(site_config_path)
        if site_config_file.is_file():
            with open(site_config_file, 'r') as f:
                data = f.read()
            return cls.from_json(data)
        return cls()

    def save(self) -> None:
        site_config_path = os.getenv('DEDAVERSE_SITE_CONFIG')
        if not site_config_path:
            return
        site_config_file = Path(site_config_path)
        site_config_dir = site_config_file.parent
        try:
            site_config_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        # TODO: check if we can write to the file
        _write_json(site_config_file, self.to_dict())


@dataclass_json
@dataclass
class ProjectConfig:
    """Project-level configuration for a Dedaverse project.

    Stored at ``{rootdir}/.dedaverse/project.cfg``. Defines project metadata,
    asset types, plugins, services, and apps for the project.

    Attributes:
        name: Project display name.
        rootdir: Project root directory on disk.
        prim_name: Token used as the USD prim name in metadata (must be a valid
            prim identifier). Used for .dedaverse/{prim_name}.usda and the root
            prim path. If unset when loading, derived from name.
        cfg_path: Path to the config file; defaults to
            ``{rootdir}/.dedaverse/project.cfg`` if unset.
        key: Optional short identifier (e.g. "FEN").
        hdr_images_dir: Optional directory path for HDR/environment textures (dome light).
        lights_root: Optional directory path for lights (relative to rootdir or absolute).
        materials_root: Optional directory path for materials (relative to rootdir or absolute).
        project_type: Project type for asset type mapping during creation.
        asset_types: List of asset type names for this project.
        plugins: List of plugin configurations.
        services: List of service names.
        apps: List of application configurations (exposed in Apps panel).
        validation_profile: Name of the ``deda.core.validate`` profile (``unreal``, ``unity``,
            ``godot`` or ``render``) assets are checked against; None means the default (``unreal``).
    """

    name: str
    rootdir: str
    prim_name: str | None = None

    cfg_path: str | None = None
    key: str | None = None
    hdr_images_dir: str | None = None
    lights_root: str | None = None
    materials_root: str | None = None

    project_type: str | None = None

    asset_types: list[str] = field(default_factory=list)

    plugins: list[PluginConfig] = field(default_factory=list)

    services: list[ServiceConfig] = field(default_factory=list)

    apps: list[AppConfig] = field(default_factory=list)

    validation_profile: str | None = None

    def __post_init__(self) -> None:
        """Set prim_name from name if unset; add default Dedaverse viewer app when apps empty."""
        if self.prim_name is None or not str(self.prim_name).strip():
            self.prim_name = _sanitize_prim_name(self.name)
        if not self.apps:
            self.apps.append(AppConfig(
                name='Dedaverse',
                version='',
                command='python -m deda.core.viewer',
                icon_path='',
                install_url='',
                help_url='',
                enabled=True,
            ))
    
    def __eq__(self, other):
        return self.name == str(other) 
    
    def __hash__(self):
        return hash(self.name)  
    
    def __str__(self):
        return self.name
    
    @property
    def is_writable(self) -> bool:
        """True if the project config file can be written."""
        if not self.cfg_path:
            return True
        if not Path(self.cfg_path).is_file():
            return True
        return os.access(self.cfg_path, os.W_OK)
    
    @classmethod
    def load(cls, path: str | Path) -> 'ProjectConfig | None':
        """Load project config from a path.

        Args:
            path: Path to project root dir or to project.cfg. If a directory,
                looks for ``.dedaverse/project.cfg`` inside.

        Returns:
            ProjectConfig if file exists, else None.
        """
        if not path:
            log.error('Project must have a config path to load from.')
            return
        path_obj = Path(path)
        if path_obj.is_dir():
            path_obj = path_obj / '.dedaverse' / 'project.cfg'
        path_str = path_obj.as_posix()
        if not path_obj.is_file():
            log.warning(f'Project config does not exist. {path_str}')
            return
        with open(path_obj, 'r') as f:
            data = f.read()
        project = cls.from_json(data)
        # Ensure future saves will go to the same file on disk.
        project.cfg_path = path_str
        if project.prim_name is None or not project.prim_name.strip():
            project.prim_name = _sanitize_prim_name(project.name)
        return project

    def save(self) -> None:
        if not self.is_writable:
            return
        if not self.cfg_path:
            if not self.rootdir:
                log.error('Cannot save the project config file because neither rootdir or cfg_path are set for the project.')
                return
            cfg_path_obj = Path(self.rootdir) / '.dedaverse' / 'project.cfg'
            self.cfg_path = cfg_path_obj.as_posix()
        project_config_path = Path(self.cfg_path)
        project_config_dir = project_config_path.parent
        try:
            project_config_dir.mkdir(parents=True, exist_ok=True)
        except OSError as err:
            if 'already exists' not in str(err):
                log.error(err)
        # TODO: check if we can write to the file (ie, p4 managed file, or system permissions)
        _write_json(self.cfg_path, self.to_dict())
    
    
@dataclass_json
@dataclass
class UserConfig:
    """Per-user configuration stored at ``~/.dedaverse/user.cfg``.

    Attributes:
        current_project: Name of the currently active project.
        projects: Map of project name to rootdir (or ProjectConfig when loaded).
        roles: User roles (e.g. animator, rigger, concept artist).
        assets_panel_path: Per-project Assets panel view path (project name -> list of
            collection names from root to current level); empty list means project root.
        plugins: List of plugin configurations.
        services: List of service configurations.
        apps: List of application configurations.
    """

    current_project: str | None = None
    projects: dict[str, str] = field(default_factory=dict)
    roles: list[str] = field(default_factory=list)
    # Per-project path in the Assets panel: project name -> list of collection names from root to current view
    assets_panel_path: dict[str, list[str]] = field(default_factory=dict)

    plugins: list[PluginConfig] = field(default_factory=list)
    services: list[ServiceConfig] = field(default_factory=list)
    apps: list[AppConfig] = field(default_factory=list)

    @property
    def is_writable(self) -> bool:
        """True if the user config file can be written."""
        user_config_path = Path.home() / '.dedaverse' / 'user.cfg'
        if not user_config_path.is_file():
            # File doesn't exist yet, check if we can create it
            user_config_dir = user_config_path.parent
            return os.access(user_config_dir, os.W_OK) if user_config_dir.exists() else False
        return os.access(user_config_path, os.W_OK)

    @classmethod
    def load(cls) -> 'UserConfig':
        """Load user config from ~/.dedaverse/user.cfg.

        A file that cannot be understood is renamed to ``user.cfg.damaged-<time>``, so that Dedaverse starts and
        the next save does not replace it.

        Returns:
            UserConfig. Creates empty config if file does not exist or is damaged.
        """
        user_config_path = Path.home() / '.dedaverse' / 'user.cfg'
        if user_config_path.is_file():
            with open(user_config_path, 'r') as f:
                data = f.read()
            try:
                return cls.from_json(data)
            except (AttributeError, KeyError, TypeError, ValueError) as err:
                kept = user_config_path.with_name(f'user.cfg.damaged-{datetime.now():%Y%m%d-%H%M%S-%f}')
                user_config_path.rename(kept)
                log.error(f'The user config is damaged and was renamed to {kept}. Starting with an empty one: {err!r}')
        return cls()
    
    def add_project(self, project: ProjectConfig) -> None:
        """Add a project to the user's project list.

        Args:
            project: ProjectConfig to add.

        Raises:
            TypeError: If project is not a ProjectConfig.
        """
        if not isinstance(project, ProjectConfig):
            raise TypeError('Project must be a valid ProjectConfig!')
        self.projects[project.name] = project
        
    def load_project(self, proj_name: str) -> None:
        """Load the ProjectConfig for the given project from disk.

        Replaces the rootdir entry in projects with the loaded ProjectConfig.

        Args:
            proj_name: Name of the project to load.

        Raises:
            ValueError: If proj_name is not in the project list.
        """
        if proj_name not in self.projects:
            raise ValueError(f'Cannot load project {proj_name}!')
        if isinstance(self.projects[proj_name], ProjectConfig):
            return # already loaded
        rootdir = self.projects[proj_name]
        self.projects[proj_name] = ProjectConfig.load(rootdir)
        # check for proj name change that may have been changed elsewhere
        if self.projects[proj_name].name != proj_name:
            self.projects[self.projects[proj_name].name] = self.projects[proj_name]
            del self.projects[proj_name]
            if self.current_project == proj_name:
                self.current_proj = self.projects[proj_name].name
    
    def save(self) -> None:
        """Persist user config to ~/.dedaverse/user.cfg."""
        user_config_path = Path.home() / '.dedaverse' / 'user.cfg'
        user_config_dir = user_config_path.parent
        try:
            user_config_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            pass
        data = self.to_dict()
        proj_map = dict()
        for name, project in data['projects'].items():
            if isinstance(project, str):
                proj_map[name] = project
            elif isinstance(project, ProjectConfig):
                proj_map[name] = project.rootdir
            else:
                proj_map[name] = project['rootdir']
        data['projects'] = proj_map
        _write_json(user_config_path, data)
    

class LayeredConfig:
    """Singleton providing merged site, user, and project configuration.

    Use ``LayeredConfig.instance()`` to get the singleton. On first access,
    site and user config are loaded. Project config is loaded on demand when
    ``current_project`` or ``projects`` is accessed.
    """

    # Default studio app when no site config file is loaded (so Dedaverse viewer is always available)
    _DEFAULT_STUDIO_APP = AppConfig(
        name='Dedaverse',
        version='',
        command='python -m deda.core.viewer',
        icon_path='',
        install_url='',
        help_url='',
        enabled=True,
    )

    def __init__(self):
        
        self._all_projects = {}
        
        # The site config is loaded to include the settings for all users and all projects
        # This is retrieved via env var, and set up by system administrators or pipeline teams
        self._site_config = SiteConfig.load()
        # When no site config exists or it has no apps, ensure studio layer has Dedaverse so it is inherited
        if self._site_config is None:
            self._site_config = SiteConfig(
                name=None,
                plugin_urls=[],
                plugins=[],
                services=[],
                apps=[self._DEFAULT_STUDIO_APP],
                projects={},
            )
        elif not self._site_config.apps:
            self._site_config.apps = [self._DEFAULT_STUDIO_APP]
               
        # Loaded first, when the system starts. If not found, opens up a <new project>
        self._user_config = UserConfig.load()
        
    def __new__(cls):
        if not hasattr(cls, '_instance'):
            cls._instance = super().__new__(cls)
        return cls._instance 
    
    @classmethod
    def instance(cls) -> 'LayeredConfig':
        """Return the LayeredConfig singleton, loading the site and user config on first use."""
        if not hasattr(cls, '_instance'):
            return cls()
        return cls._instance
               
    @property
    def user(self) -> UserConfig:
        """The user configuration."""
        return self._user_config

    @property
    def site(self) -> 'SiteConfig | None':
        """The site (studio) configuration, if loaded."""
        return self._site_config

    def get_merged_apps(self) -> list[AppConfig]:
        """Return apps from site, user, and current project layers.
        Later layers override earlier when the same app name exists.
        Order: site first, then user, then project.
        """
        merged: list[AppConfig] = []
        by_name: dict[str, int] = {}
        site_apps = (self._site_config.apps if self._site_config else []) or []
        user_apps = self.user.apps or []
        project_apps = (self.current_project.apps if self.current_project else []) or []
        for app in site_apps + user_apps + project_apps:
            if app.name in by_name:
                merged[by_name[app.name]] = app
            else:
                by_name[app.name] = len(merged)
                merged.append(app)
        return merged

    def get_app_layer_info(self, app_name: str) -> tuple[str, bool]:
        """Return the layer name and writability for the given app.
        
        Args:
            app_name: Name of the app to check.
            
        Returns:
            Tuple of (layer_name, is_writable) where layer_name is 'site', 'user', or 'project'.
            If app is not found, returns ('project', True) as default.
        """
        # Check in reverse order (project -> user -> site) to find the layer that defines this app
        if self.current_project:
            project_apps = self.current_project.apps or []
            for app in project_apps:
                if app.name == app_name:
                    return ('project', self.current_project.is_writable)
        
        user_apps = self.user.apps or []
        for app in user_apps:
            if app.name == app_name:
                return ('user', self.user.is_writable)
        
        if self._site_config:
            site_apps = self._site_config.apps or []
            for app in site_apps:
                if app.name == app_name:
                    return ('site', self._site_config.is_writable)
        
        # Default to project layer (shouldn't happen if app exists)
        return ('project', True)

    def get_merged_services(self) -> list[ServiceConfig]:
        """Return services from site, user, and current project layers.
        Later layers override earlier when the same service name exists.
        Order: site first, then user, then project.
        """
        merged: list[ServiceConfig] = []
        by_name: dict[str, int] = {}
        site_services = (self._site_config.services if self._site_config else []) or []
        user_services = self.user.services or []
        project_services = (self.current_project.services if self.current_project else []) or []
        for service in site_services + user_services + project_services:
            if service.name in by_name:
                merged[by_name[service.name]] = service
            else:
                by_name[service.name] = len(merged)
                merged.append(service)
        return merged

    def get_service_layer_info(self, service_name: str) -> tuple[str, bool]:
        """Return the layer name and writability for the given service.
        
        Args:
            service_name: Name of the service to check.
            
        Returns:
            Tuple of (layer_name, is_writable) where layer_name is 'site', 'user', or 'project'.
            If service is not found, returns ('project', True) as default.
        """
        # Check in reverse order (project -> user -> site) to find the layer that defines this service
        if self.current_project:
            project_services = self.current_project.services or []
            for service in project_services:
                if service.name == service_name:
                    return ('project', self.current_project.is_writable)
        
        user_services = self.user.services or []
        for service in user_services:
            if service.name == service_name:
                return ('user', self.user.is_writable)
        
        if self._site_config:
            site_services = self._site_config.services or []
            for service in site_services:
                if service.name == service_name:
                    return ('site', self._site_config.is_writable)
        
        # Default to project layer (shouldn't happen if service exists)
        return ('project', True)

    @property
    def current_project(self) -> ProjectConfig | None:
        if not self.user.projects or not self.user.current_project:
            return
        project = self.user.projects[self.user.current_project]
        if not isinstance(project, ProjectConfig):
            # Cache the loaded project config from the cfg file in the rootdir
            data = ProjectConfig.load(project)
            if not data:
                data = ProjectConfig(name=self.user.current_project, rootdir=project)
            assert data
            if data:
                self.user.projects[self.user.current_project] = data
        return self.user.projects[self.user.current_project]
    
    @current_project.setter
    def current_project(self, project: ProjectConfig) -> None:
        if not isinstance(project, ProjectConfig):
            raise TypeError('Current project must be a ProjectConfig type!')
        #if project not in self.projects:
        #    raise ValueError(f'Project {project} is not in the user config list of available projects!')
        if project not in self.user.projects:
            # we should only get here if the project is not defined at the site level
            self.user.add_project(project)        
        self.user.current_project = str(project) 
        
    @property
    def projects(self):
        """Iterate over all projects (loaded on demand)."""
        data = dict(self.user.projects)
        for project_name, project in data.items():
            if isinstance(project, str):
                proj = ProjectConfig.load(project)
                if not proj:
                    proj = ProjectConfig(name=project_name, rootdir=project)
                self.user.projects[project_name] = proj
                project = proj
            yield project
            
    def get_project(self, name: str) -> ProjectConfig | None:
        """Return the ProjectConfig for the given project name."""
        for project in self.projects:
            if project.name == name:
                return project
            
    def save(self) -> None:
        """Persist user and site config to disk."""
        self._user_config.save()
        if self._site_config:
            self._site_config.save()


def _write_json(path: str | Path, data: dict[str, Any]) -> None:
    """Write a config file so that a crash or an error part way leaves the old file as it was.

    Args:
        path: The file. If it is a link, the file it leads to is written.
        data: What to write.

    Raises:
        PermissionError: If the file is read-only, for example because it is not checked out.
        TypeError: If the data cannot be written as JSON.
        OSError: If the file cannot be written.
    """
    text = json.dumps(data, sort_keys=True, indent=4)
    target = Path(path).resolve()
    if target.exists() and not os.access(target, os.W_OK):
        raise PermissionError(f'{target} is read-only.')
    temporary = None
    try:
        handle, temporary = tempfile.mkstemp(prefix=f'{target.name}.', suffix='.tmp', dir=target.parent)
        with open(handle, 'w', encoding='utf-8') as file:
            file.write(text)
            file.flush()
            os.fsync(file.fileno())
        if target.exists():
            shutil.copymode(target, temporary)
        else:
            # mkstemp makes a private file, but a new config gets the usual access.
            umask = os.umask(0)
            os.umask(umask)
            os.chmod(temporary, 0o666 & ~umask)
        os.replace(temporary, target)
    except PermissionError as err:
        # The folder is read-only, or on Windows another program has the file open.
        log.debug(f'Writing {target} in place: {err}')
        target.write_text(text, encoding='utf-8')
    finally:
        if temporary is not None:
            Path(temporary).unlink(missing_ok=True)
