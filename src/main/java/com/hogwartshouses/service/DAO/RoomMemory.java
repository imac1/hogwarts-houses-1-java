package com.hogwartshouses.service.DAO;

import com.hogwartshouses.model.Room;
import org.springframework.stereotype.Repository;

import java.util.ArrayList;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Set;

@Repository
public class RoomMemory implements RoomDAO {

    private Set<Room> rooms;

    public RoomMemory(Set<Room> rooms) {
        this.rooms = new LinkedHashSet<>(rooms);

        for (int i = 1; i <= 4; i++) {
            this.rooms.add(Room.builder()
                    .id("ROOM_" + i)
                    .build());
        }
    }

    @Override
    public List<Room> getAllRooms() {
        return new ArrayList<>(rooms);
    }

    @Override
    public Room addRoom(Room room) {
        return null;
    }
}