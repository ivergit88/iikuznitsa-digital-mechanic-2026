const {test} = require("node:test");
const assert = require("node:assert/strict");
const {matchesVehicle} = require("../web/fleet-search.js");

const car = {vehicle_id:"M333YK47", name:"МАЗ-5337", engine:"ЯМЗ-236М2", garage:"Г-102"};
test("a mechanic can type a Russian plate from a Russian keyboard", () => {
  assert.ok(matchesVehicle(car,"м 333 ук 47"));
  assert.ok(matchesVehicle(car,"м333"));
  assert.ok(matchesVehicle(car,"M333YK47"));
  assert.equal(matchesVehicle(car,"М334УК47"),false);
});
test("name, engine and garage number remain searchable", () => {
  for(const value of ["маз", "236м2", "Г-102", ""]) assert.ok(matchesVehicle(car,value));
});
