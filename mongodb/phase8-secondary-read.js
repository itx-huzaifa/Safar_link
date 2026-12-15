// Poll one explicitly secondary-preferred replica-set connection for a marker.
const {topology, authenticated, check, worked} = require("/opt/safarlink/mongodb/helpers.js");
const region = process.env.P8_REGION;
const expected = topology.shards.find((item) => item.zone === region);
check(expected && process.env.P8_ID, "Missing region or marker id");
check(process.env.P8_MEMBER && process.env.P8_PRIMARY, "Missing selected secondary or primary");
const connection = new Mongo("mongodb://" + process.env.P8_MEMBER + "/admin?directConnection=true&serverSelectionTimeoutMS=5000");
const admin = connection.getDB("admin");
authenticated(admin.auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
const hello = admin.runCommand({hello: 1});
worked(hello);
check(hello.secondary === true, "Read-preferred connection did not select a secondary");
const database = connection.getDB(process.env.MONGODB_DATABASE || "safarlink");
const started = Date.now();
let document = null;
while (Date.now() - started < 20000) {
    document = database.Booking_Activity.findOne({_id: process.env.P8_ID, region});
    if (document) break;
    sleep(25);
}
const ownStatus = admin.runCommand({replSetGetStatus: 1});
worked(ownStatus);
const member = ownStatus.members.find((item) => item.name === hello.me);
const primaryConnection = new Mongo("mongodb://" + process.env.P8_PRIMARY + "/admin?directConnection=true&serverSelectionTimeoutMS=5000");
authenticated(primaryConnection.getDB("admin").auth(process.env.MONGO_ROOT_USERNAME, process.env.MONGO_ROOT_PASSWORD));
const primaryStatus = primaryConnection.getDB("admin").runCommand({replSetGetStatus: 1});
worked(primaryStatus);
const applied = ownStatus.optimes?.lastAppliedWallTime;
const primaryApplied = primaryStatus.optimes?.lastAppliedWallTime;
print(JSON.stringify({region, member: hello.me, secondary: hello.secondary,
    found: Boolean(document), visibilityMs: document ? Date.now() - started : null,
    observedMemberState: member?.stateStr || "unknown",
    memberAppliedWallTime: applied || null, primaryAppliedWallTime: primaryApplied || null,
    replicationLagMs: applied && primaryApplied ? Math.max(0, primaryApplied.getTime() - applied.getTime()) : null}));
