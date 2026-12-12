import { describe, expect, it } from "vitest";
import { PERSON_KEY, person } from "./person.ts";

describe("person", () => {
  it("keeps only the id and the name", () => {
    person.remember({ id: 4, name: "Ada", email: "ada@example.com", is_admin: true });
    expect(JSON.parse(localStorage.getItem(PERSON_KEY)!)).toEqual({ id: 4, name: "Ada" });
    expect(person.recall()).toEqual({ id: 4, name: "Ada" });
    person.forget();
    expect(person.recall()).toBeNull();
  });
});
