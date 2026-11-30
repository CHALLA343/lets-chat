import { MongoClient } from "mongodb";

const uri = "mongodb+srv://yashvivobook_db_user:SJDnxHAZ9twn93Vd@cluster0.w4lvdbq.mongodb.net/?retryWrites=true&w=majority";

const client = new MongoClient(uri);

async function connectDB() {
  try {
    await client.connect();
    console.log("Connected to MongoDB Atlas");
  } catch (error) {
    console.error("Connection error:", error);
  }
}

connectDB();