const {topology, check, worked, authenticated} = require("/opt/safarlink/mongodb/helpers.js");
const admin = db.getSiblingDB("admin");
authenticated(admin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
check(admin.runCommand({hello: 1}).msg === "isdbgrid", "Must connect through mongos");
let existing = admin.runCommand({listShards: 1});
worked(existing);
const transitioned = !existing.shards.some((shard) => shard._id === "config");
if (transitioned) {
    // Official MongoDB 8.0 mechanism: adds the CSRS as the shard named 'config'.
    worked(admin.runCommand({transitionFromDedicatedConfigServer: 1}));
}
for (const shard of topology.shards) {
    existing = admin.runCommand({listShards: 1});
    worked(existing);
    if (!existing.shards.some((item) => item._id === shard.shardId)) {
        check(!shard.configServer, "Official config-shard transition did not register Lahore");
        const connection = shard.name + "/" + shard.members.map((host) => host + ":27017").join(",");
        worked(admin.runCommand({addShard: connection, name: shard.shardId}));
    }
    worked(admin.runCommand({addShardToZone: shard.shardId, zone: shard.zone}));
    for (const collection of topology.collections) {
        // Reserve metadata for future collections; do not create schemas or data.
        worked(admin.runCommand({
            updateZoneKeyRange: process.env.MONGODB_DATABASE + "." + collection,
            min: {region: shard.zone, _id: new MinKey()},
            max: {region: shard.zone, _id: new MaxKey()},
            zone: shard.zone
        }));
    }
}
const final = admin.runCommand({listShards: 1});
worked(final);
check(final.shards.length === 3, "Expected exactly three registered shards");
print(JSON.stringify({
    configShardMechanism: "transitionFromDedicatedConfigServer",
    transitionApplied: transitioned,
    configShardId: "config", configShardRegion: "Lahore",
    shardsRegistered: final.shards.length, zonesConfigured: 3, reservedZoneRanges: 9
}));
