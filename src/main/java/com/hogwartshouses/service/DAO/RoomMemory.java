package com.hogwartshouses.service.DAO;

import com.hogwartshouses.model.Room;
import org.springframework.stereotype.Repository;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

@Repository
public class RoomMemory implements RoomDAO {

    private final Set<Room> rooms;
    private int nextRoomNumber = 1;

    public RoomMemory(Set<Room> rooms) {
        this.rooms = new LinkedHashSet<>(rooms);

        for (int i = 1; i <= 4; i++) {
            createRoom();
        }
    }

    @Override
    public synchronized List<Room> getAllRooms() {
        return new ArrayList<>(rooms);
    }

    @Override
    public Room addRoom(Room room) {
        return null;
    }

    @Override
    public synchronized Room createRoom() {
        Room room;
        do {
            room = Room.builder().id("ROOM_" + nextRoomNumber++).build();
        } while (!rooms.add(room));
        return room;
    }
}
