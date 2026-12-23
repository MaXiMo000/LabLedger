import { describe, expect, it } from "vitest";
import demoAdapter, { requestKey, search } from "./adapter";
import saved from "./data/api.json";

const ask = (config) => demoAdapter({ method: "get", params: {}, ...config });
const patientId = saved.answers["/patients"][0].id;

describe("the demo's answers", () => {
  it("answers a read with what the API answered for it", async () => {
    const r = await ask({ url: `/observations/${patientId}/series`, params: { loinc: "2345-7" } });
    expect(r.status).toBe(200);
    expect(r.data.loinc_code).toBe("2345-7");
    expect(r.data.points).toHaveLength(6);
  });

  it("hands each screen its own copy", async () => {
    const first = await ask({ url: "/patients" });
    first.data[0].display_name = "changed";
    expect((await ask({ url: "/patients" })).data[0].display_name).toBe("Sample Patient");
  });

  it("refuses a write, without signing the visitor out of the demo", async () => {
    const config = { method: "post", url: `/review/item/x/confirm`, data: "{}" };
    const error = await demoAdapter(config).catch((e) => e);
    expect(error.response.status).toBe(403);
    expect(error.response.headers["x-credential-valid"]).toBe("1");
    expect(error.response.data.detail).toMatch(/nothing in it can be changed/);
  });

  it("says so when a read is not part of the demo", async () => {
    const error = await ask({ url: "/auth/export" }).catch((e) => e);
    expect(error.response.status).toBe(404);
  });

  it("restores the demo's session on a reload", async () => {
    const r = await demoAdapter({ method: "post", url: "/auth/refresh" });
    expect(r.data.access_token).toBeTruthy();
  });
});

describe("requestKey", () => {
  it("sorts the parameters, as the export saved them", () => {
    expect(requestKey("/a", { z: "1", b: "2" })).toBe("/a?b=2&z=1");
    expect(requestKey("/a", { q: undefined })).toBe("/a");
    expect(requestKey("/a")).toBe("/a");
  });
});

describe("search", () => {
  const answers = {
    "/review/loinc/search?q=sodium": [
      { loinc_code: "2951-2", display: "Sodium [Moles/volume] in Serum or Plasma" },
    ],
    "/review/loinc/search?q=potassium": [
      { loinc_code: "2823-3", display: "Potassium [Moles/volume] in Serum or Plasma" },
    ],
  };

  it("finds every saved hit holding each word typed", () => {
    expect(search(answers, "sod serum").map((h) => h.loinc_code)).toEqual(["2951-2"]);
    expect(search(answers, "2823")).toHaveLength(1);
    expect(search(answers, "plasma")).toHaveLength(2);
    expect(search(answers, "glucose")).toEqual([]);
  });
});
