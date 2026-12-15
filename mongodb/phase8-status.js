// Read-only replica-set status from inside the Compose network.
const {topology, authenticated, check, worked} = require("/opt/safarlink/mongodb/helpers.js");
const region = process.env.P8_REGION;
const expected = topology.shards.find((item) => item.zone === region);
check(expected, "Unknown Phase 8 region");
const hosts = expected.members.map((member) => member + ":27017").join(",");
const connection = new Mongo("mongodb://" + hosts + "/admin?replicaSet=" + expected.name + "&serverSelectionTimeoutMS=4000");
authenticated(connection.getDB("admin").auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
const result = connection.getDB("admin").runCommand({replSetGetStatus: 1});
worked(result);
print(JSON.stringify({region, replicaSet: result.set, members: result.members.map((member) => ({
    host: member.name, state: member.stateStr, health: member.health,
    optimeDate: member.optimeDate, lastAppliedWallTime: member.lastAppliedWallTime
})), primary: result.members.find((member) => member.stateStr === "PRIMARY")?.name || null}));
