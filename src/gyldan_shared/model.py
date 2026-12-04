"""Native scripting conveniences inherited by the complete Core Py adapter.

Sessions return CoreHandle, which adds the Core Py provider methods to these
script and CLI helpers. The C++ Engine owns validation, storage and history.
"""
from contextlib import contextmanager

from gyldan_core import StagingIOError, Version
from gyldan_core.migrations import in_migration_callback, reject_migration_reentry


class NativeHandle:
    def __init__(self, database, capsule):
        self._database = database
        self._capsule = capsule
        self.last_commit = None

    def _call(self, operation, *arguments):
        db = self._database
        return db._extension.model_call(
            db._capsule, self._capsule, operation, arguments, in_migration_callback(),
        )

    @property
    def version(self):
        """Exact rooted capture, including link order and visibility boundaries."""
        return Version.from_bytes(self._call("version"))

    @property
    def change(self):
        return self.version.layers[0].change_number

    def at(self, change):
        """Read-only view at a committed, receiver-local change number."""
        if type(change) is not int or change < 0:
            raise ValueError("change must be a nonnegative integer")
        return NativeHandle(self._database, self._call("at", change))

    def previous_change(self, before=None):
        return self._call("previous", self.change if before is None else before)

    def versions(self):
        number = self.change
        while number is not None:
            yield number
            number = self.previous_change(number)

    def start_transaction(self):
        reject_migration_reentry()
        self._call("begin")

    def commit(self):
        reject_migration_reentry()
        self.last_commit = self._call("commit")
        return self.last_commit

    def rollback(self):
        reject_migration_reentry()
        self._call("rollback")

    @contextmanager
    def transaction(self):
        self.start_transaction()
        try:
            yield self
        except BaseException as error:
            try:
                self.rollback()
            except BaseException as cleanup:
                error.add_note(f"rollback also failed: {cleanup}")
            raise
        else:
            try:
                self.commit()
            except StagingIOError as error:
                try:
                    self._call("acknowledge_staging_failure", error.handle_uuid,
                               error.transaction_uuid)
                except BaseException as cleanup:
                    error.add_note(f"rollback also failed: {cleanup}")
                raise

    def concept_id(self, name):
        return self._call("find_concept", name)

    def create_record(self, concept, values=None):
        reject_migration_reentry()
        return self._call("create", self.concept_id(concept), "",
                          [(name, None, value) for name, value in (values or {}).items()])

    def set(self, instance, property_name, value, *, key=None):
        reject_migration_reentry()
        self._call("set", instance, property_name, key, value)

    def remove(self, instance, property_name, *, key=None):
        """Remove a property value; this does not delete the instance."""
        reject_migration_reentry()
        self._call("remove", instance, property_name, key)

    def define_concept(self, name, properties=None, *, extends=()):
        """Create a concept and attach property definitions in this transaction.

        A property is either a type name or a dict containing property_type,
        required, default, shape, target_concept, element_type or value_type.
        target_concept names a concept visible to this handle.
        """
        reject_migration_reentry()
        identity = self._call("create", self.concept_id("concept"), name, [])
        for parent in extends:
            parent_id = self.concept_id(parent)
            self.set(identity, "extends", {"$ref": parent_id}, key=parent_id)
        for field, specification in (properties or {}).items():
            metadata = ({"property_type": specification} if isinstance(specification, str)
                        else dict(specification))
            metadata.setdefault("required", False)
            if "target_concept" in metadata:
                metadata["target_concept"] = {"$ref": self.concept_id(metadata["target_concept"])}
            definition = self._call("create", self.concept_id("property"), field,
                                    [(key, None, value) for key, value in metadata.items()])
            self.set(identity, "properties", {"$ref": definition}, key=field)
        return identity

    def record(self, identity):
        concept, fields = self._call("read", identity)
        properties = {}
        keyed = {}
        for name, key, value in fields:
            if key is None:
                properties[name] = value
            else:
                keyed.setdefault(name, []).append({"key": key, "value": value})
        return {"id": identity, "concept": concept, "properties": properties, "keyed": keyed}

    def records(self, concept, *, offset=0, limit=None):
        """Read one committed snapshot; pagination currently uses a scan."""
        if type(offset) is not int or offset < 0 or (limit is not None and (type(limit) is not int or limit < 0)):
            raise ValueError("offset and limit must be nonnegative integers")
        view = self.at(self.change)
        identities = view._call("instances", view.concept_id(concept))
        end = None if limit is None else offset + limit
        return [view.record(identity) for identity in identities[offset:end]]

    def install_folders(self):
        """Install the ordinary FolderEntry/Folder concepts in a transaction.

        Call once on a new schema. Existing/conflicting concept names are refused.
        Folders form a reference graph, not filesystem directories.
        """
        self.define_concept("FolderEntry", {"name": "string"})
        self.define_concept("Folder", {"entries": {
            "property_type": "concept_instance", "shape": "map", "target_concept": "FolderEntry"
        }}, extends=("FolderEntry",))

    def add_to_folder(self, folder, entry):
        self.set(folder, "entries", {"$ref": entry}, key=entry)

    def remove_from_folder(self, folder, entry):
        self.remove(folder, "entries", key=entry)
