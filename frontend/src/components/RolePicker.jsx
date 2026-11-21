import { ALL_ROLES, ROLE_NAMES } from "../lib/roles.js";

/** Checkboxes for the five roles. value: list of role keys. */
export default function RolePicker({ value, onChange }) {
  function toggle(role) {
    onChange(value.includes(role) ? value.filter((r) => r !== role) : [...value, role]);
  }
  return (
    <div className="role-picker">
      {ALL_ROLES.map((role) => (
        <label key={role}>
          <input type="checkbox" checked={value.includes(role)} onChange={() => toggle(role)} /> {ROLE_NAMES[role]}
        </label>
      ))}
    </div>
  );
}
