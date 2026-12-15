const {topology, check, worked, authenticated} = require("/opt/safarlink/mongodb/helpers.js");
const admin = db.getSiblingDB("admin");
authenticated(admin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
const hello = admin.runCommand({hello: 1});
worked(hello);
check(hello.msg === "isdbgrid", "Client must reach mongos");
check(hello.logicalSessionTimeoutMinutes > 0, "Logical sessions must be supported");
const concern = admin.runCommand({getDefaultRWConcern: 1});
worked(concern);
check(concern.defaultWriteConcern && concern.defaultWriteConcern.w === "majority",
      "Cluster default writes must require a majority");
const result = admin.runCommand({listShards: 1});
worked(result);
check(result.shards.length === 3, "Expected exactly three shards");
check(result.shards.some((shard) => shard._id === "config"), "Config shard is missing");
const config = db.getSiblingDB("config");
const database = process.env.MONGODB_DATABASE;
for (const shard of topology.shards) {
    const registration = result.shards.find((item) => item._id === shard.shardId);
    check(registration, "Missing shard " + shard.shardId);
    const [setName, hosts] = registration.host.split("/");
    check(setName === shard.name, "Shard points to the wrong replica set");
    check(hosts.split(",").sort().join(",") === shard.members.map((host) => host + ":27017").sort().join(","),
          "Unexpected hosts in shard registration");
    check(JSON.stringify(config.shards.findOne({_id: shard.shardId}).tags) === JSON.stringify([shard.zone]),
          "Incorrect regional zone membership");
    for (const collection of topology.collections) {
        const ranges = config.tags.find({ns: database + "." + collection, tag: shard.zone}).toArray();
        check(ranges.length === 1, "Expected one reserved range per region and namespace");
        check(EJSON.stringify(ranges[0].min) === EJSON.stringify({region: shard.zone, _id: new MinKey()}), "Wrong lower zone bound");
        check(EJSON.stringify(ranges[0].max) === EJSON.stringify({region: shard.zone, _id: new MaxKey()}), "Wrong upper zone bound");
    }
}
const applicationCollections = db.getSiblingDB(database).getCollectionNames();
const namespaces = topology.collections.map((name) => database + "." + name);
check(config.tags.countDocuments({ns: {$in: namespaces}}) === 9, "Expected nine reserved zone ranges");
print(EJSON.stringify({
    router: hello.msg, configShardRegion: "Lahore", configShardId: "config",
    logicalSessionTimeoutMinutes: hello.logicalSessionTimeoutMinutes,
    defaultWriteConcern: concern.defaultWriteConcern,
    defaultWriteConcernSource: concern.defaultWriteConcernSource,
    shards: result.shards,
    zoneMembership: config.shards.find({}, {_id: 1, tags: 1}).toArray(),
    zoneRanges: config.tags.find({ns: {$in: namespaces}}, {_id: 0}).toArray(),
    applicationCollections: applicationCollections,
    applicationDataDistribution: "Infrastructure check only; verify_schema tests schema and regional placement"
}));
