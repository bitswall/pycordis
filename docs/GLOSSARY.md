# pycordis

A runtime for applications assembled from parts that can be added, replaced and removed while running.

## Language

**Component**:
A unit of behavior that can be instantiated in a **Context**. It declares the **Services** it requires.
_Avoid_: Plugin (for the unit of code), module

**Plugin** (插件):
An installable package that contains one or more **Components**. This is what a marketplace lists.
_Avoid_: Extension, add-on

**Marketplace** (插件市场):
A source in which **Plugins** can be found. It is itself provided by a **Plugin**, so anyone can offer another one.
_Avoid_: Store, registry (for the source of plugins)

**Language pack** (语言包):
The texts of a **Plugin** in one language, kept apart from its code.
_Avoid_: Locale (for the texts), translation file

**Tool** (工具):
A function of a **Plugin** that programs outside the application may call by name, in particular AI programs.
_Avoid_: Command (which a person enters), action, function

**Skill** (技能):
Instructions that teach an AI program how to do a task. pycordis delivers them, but does not carry them out.
_Avoid_: Prompt, tool

**Context**:
The environment through which a **Component** reaches everything outside itself.
_Avoid_: Container, scope

**Fiber**:
One running instance of a **Component**, with its own configuration and lifecycle.
_Avoid_: Instance, plugin state

**Effect**:
A change to the environment that carries its own inverse, owned by a **Fiber**.
_Avoid_: Side effect, hook

**Disposer**:
The inverse of an **Effect**.
_Avoid_: Cleanup, destructor

**Service**:
A named capability that one **Fiber** provides and others require.
_Avoid_: Dependency, provider

**Realm**:
The region in which a **Service** name refers to one particular implementation.
_Avoid_: Namespace, scope

**Def site**:
The place where the accessing code was defined, which decides what **Services** it may reach.

**Use site**:
The place where a **Service** is consumed, which owns the **Effects** made on its behalf.

**Declaration**:
The description of a **Component** to run: its name, configuration and dependencies.
_Avoid_: Spec (except for the class), plugin entry

**Entry**:
A **Declaration** written in a config file, identified by its `id`.

**Group**:
An **Entry** whose configuration is a list of further entries.
_Avoid_: Folder

**Patch**:
A change applied on top of the **Entries** of a config file without changing that file.
_Avoid_: Overlay, override (for the whole patch)

**Portal**:
The way for code outside the application's thread to call into it.
_Avoid_: Bridge, proxy

**Exporter**:
A receiver of log messages, such as the console.
_Avoid_: Handler, sink, transport

**Prelude**:
The **Declarations** loaded before the config file of an application.
_Avoid_: Bootstrap

**Supervisor**:
The process that watches an application and restarts it after a failure.
_Avoid_: Daemon, parent, watchdog

**Transaction**:
One run of hot reload, in which each change is applied, aborted or skipped.
_Avoid_: Batch, refresh

**Host module**:
A module of the program that runs the application, which only a restart can replace.
_Avoid_: Core module, system module
