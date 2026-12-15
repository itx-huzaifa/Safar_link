const {topology, check, worked, authenticated} = require("/opt/safarlink/mongodb/helpers.js");
const expected = topology.shards.find((set) => set.name === process.env.REPLICA_SET);
check(expected, "Unknown replica set");
const admin = db.getSiblingDB("admin");
authenticated(admin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
const status = admin.runCommand({replSetGetStatus: 1});
worked(status);
check(status.set === expected.name, "Replica set name mismatch");
check(status.members.length === 3, "Expected three members per replica set");
check(status.members.filter((member) => member.stateStr === "PRIMARY").length === 1, "Expected one primary");
check(status.members.filter((member) => member.stateStr === "SECONDARY").length === 2, "Expected two secondaries");
const config = admin.runCommand({replSetGetConfig: 1});
worked(config);
check((config.config.configsvr === true) === expected.configServer, "Config-shard role mismatch");
check(config.config.writeConcernMajorityJournalDefault !== false, "Majority journaling must stay enabled");
check(config.config.members.map((member) => member.host).sort().join(",") ===
      expected.members.map((host) => host + ":27017").sort().join(","), "Unexpected replica hosts");
for (const member of config.config.members) {
    check(member.arbiterOnly !== true && member.votes !== 0 && member.priority !== 0,
          "All three members must be data-bearing, voting, and electable");
}
for (const member of status.members) check(member.health === 1, "An unhealthy replica member was found");
const fcv = admin.runCommand({getParameter: 1, featureCompatibilityVersion: 1});
worked(fcv);
check(fcv.featureCompatibilityVersion.version === "8.0", "Expected MongoDB FCV 8.0");
const primary = status.members.find((member) => member.stateStr === "PRIMARY");
// Heartbeat member entries can be stale. Read each member's own applied time.
const primaryConnection = new Mongo("mongodb://" + primary.name + "/admin?directConnection=true&serverSelectionTimeoutMS=5000");
const primaryAdmin = primaryConnection.getDB("admin");
authenticated(primaryAdmin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
const primaryStatus = primaryAdmin.runCommand({replSetGetStatus: 1});
worked(primaryStatus);
check(primaryStatus.myState === 1, "Primary changed during lag measurement; retry verification");
const primaryWallTime = primaryStatus.optimes.lastAppliedWallTime;
check(primaryWallTime && Number.isFinite(primaryWallTime.getTime()), "Primary applied time is missing");
const observations = [];
for (const member of status.members) {
    const connection = new Mongo("mongodb://" + member.name + "/admin?directConnection=true&serverSelectionTimeoutMS=5000");
    const memberAdmin = connection.getDB("admin");
    authenticated(memberAdmin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
    const ownStatus = memberAdmin.runCommand({replSetGetStatus: 1});
    worked(ownStatus);
    const applied = ownStatus.optimes.lastAppliedWallTime;
    check(applied && Number.isFinite(applied.getTime()), "Member applied time is missing");
    observations.push({
        host: member.name, state: member.stateStr, health: member.health,
        observedAt: new Date().toISOString(), appliedWallTime: applied,
        replicationLagSeconds: Math.max(0, (primaryWallTime - applied) / 1000),
        heartbeatReportedLagSeconds: Math.max(0, (primary.optimeDate - member.optimeDate) / 1000)
    });
}
print(JSON.stringify({
    replicaSet: status.set, region: expected.zone, shardId: expected.shardId,
    configShard: expected.configServer,
    featureCompatibilityVersion: fcv.featureCompatibilityVersion.version,
    majorityJournalDefault: config.config.writeConcernMajorityJournalDefault !== false,
    observedAt: new Date().toISOString(),
    primaryReferenceAppliedWallTime: primaryWallTime,
    lagMethod: "Direct member applied wall times relative to a primary sampled first; sequential, not simultaneous; negative differences clamped to zero",
    members: observations
}));
