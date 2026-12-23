import { Dialog } from "../../components/Dialog";

/** Before unsaved text would be lost. */
export function CloseQuestion({
  names,
  onSave,
  onDrop,
  onCancel,
}: {
  names: string[];
  onSave: () => void;
  onDrop: () => void;
  onCancel: () => void;
}) {
  return (
    <Dialog title="Save your changes?" size="small" onClose={onCancel}>
      <div className="dialog-body">
        <p>
          {names.length === 1
            ? `${names[0]} has changes that are not saved.`
            : `${names.length} files have changes that are not saved: ${names.join(", ")}.`}
        </p>
        <div className="field-row">
          <button type="button" className="btn" onClick={onDrop}>
            Do not save
          </button>
          <span className="grow" />
          <button type="button" className="btn" onClick={onCancel}>
            Cancel
          </button>
          <button type="button" className="btn primary" data-focus onClick={onSave}>
            Save
          </button>
        </div>
      </div>
    </Dialog>
  );
}
