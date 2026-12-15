// Directly inspect physical counts on each regional shard primary.
const {topology, authenticated, check, worked} = require("/opt/safarlink/mongodb/helpers.js");
const databaseName = process.env.MONGODB_DATABASE || "safarlink";
const result = [];
for (const shard of topology.shards) {
    const hosts = shard.members.map((member) => member + ":27017").join(",");
    const connection = new Mongo("mongodb://" + hosts + "/admin?replicaSet=" + shard.name + "&serverSelectionTimeoutMS=5000");
    authenticated(connection.getDB("admin").auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
    const status = connection.getDB("admin").runCommand({replSetGetStatus: 1});
    worked(status);
    const primary = status.members.find((member) => member.stateStr === "PRIMARY");
    check(primary, "No shard primary");
    const direct = new Mongo("mongodb://" + primary.name + "/admin?directConnection=true&serverSelectionTimeoutMS=5000");
    authenticated(direct.getDB("admin").auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
    const database = direct.getDB(databaseName);
    const collections = {};
    for (const name of topology.collections) {
        const counts = {};
        for (const region of topology.shards.map((item) => item.zone))
            counts[region] = database.getCollection(name).countDocuments({region});
        collections[name] = counts;
    }
    result.push({region: shard.zone, shardId: shard.shardId, primary: primary.name, collections});
}
print(JSON.stringify(result));
