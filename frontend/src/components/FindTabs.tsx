import { NavLink } from "react-router-dom";

/** Photo and Ask, the two ways to find something. The main nav keeps "Find" lit on both. */
export function FindTabs() {
  return (
    <nav className="find-tabs" aria-label="Find by">
      <NavLink to="/find" end>Photo</NavLink>
      <NavLink to="/find/ask">Ask</NavLink>
    </nav>
  );
}
