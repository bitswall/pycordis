# Edit YAML in place

Every line of a config file has a comment, and components change the file at runtime. Upstream writes the whole file again, which drops the comments. We locate the changed values with the positions reported by PyYAML, replace only their text, and check that the result has the requested data. A round-trip library such as `ruamel.yaml` would add a second YAML dependency and still not move the comments of an entry along with it.

## Consequences

A change that cannot be made in place, such as editing a value shared through an anchor, rewrites the file without comments and logs a warning.
