"use strict";
function matchesVehicle(car, text) {
  const query=text.trim().toLocaleLowerCase("ru-RU");
  if ([car.name,car.engine,car.garage].some(v=>v && v.toLocaleLowerCase("ru-RU").includes(query))) return true;
  const alphabet={"а":"a","в":"b","е":"e","к":"k","м":"m","н":"h","о":"o","р":"p","с":"c","т":"t","у":"y","х":"x"};
  const plate=query.replace(/[авекмнорстух]/g,c=>alphabet[c]).replace(/[\s-]/g,"");
  return Boolean(plate) && car.vehicle_id.toLowerCase().includes(plate);
}
if (typeof module !== "undefined") module.exports = {matchesVehicle};
